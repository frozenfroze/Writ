#!/usr/bin/env python3
"""Project-agnostic test-path resolver.

Owns all knowledge of which files are sources vs tests, how to map a source
to its test, and how to invoke the test runner. Consumed by the bash hooks
(writ-mark-pending-test.sh, writ-run-pending-tests.sh) via the CLI surface.

Configuration precedence:
  0. <git root of the file>/.claude/writ.json; a pattern with a `root` key reads
     its globs from <git root>/<root>/ (see find_test for the gate's use)
  1. <cwd>/.claude/writ.json (project-local)
  2. <skill>/bin/lib/test-paths-defaults.json (bundled)

If the project file has `extends_defaults: true` (default), project patterns
override defaults of the same name and any remaining defaults are appended.
If `extends_defaults: false`, defaults are dropped entirely.

CLI:
  match-src   <file>          -> first matching pattern name, or empty
  match-test  <file>          -> first matching pattern name, or empty
  resolve-test <src-file>     -> absolute test path if it exists, or empty
  runner-for  <test-file>     -> two lines: command, config-file (or empty)
  find-test   <src-file>      -> two lines: allow|deny, reason; empty when the
                                 file's git root has no .claude/writ.json

Always exits 0 on the CLI; bash callers treat empty stdout as no-match.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULTS_PATH = SCRIPT_DIR / "test-paths-defaults.json"

# Set by load_config when the project JSON fails to parse. Tests inspect this.
last_load_error: str | None = None


def _read_json(path: Path) -> dict:
    with path.open() as f:
        return json.load(f)


def load_config(cwd: Path | str | None = None) -> dict:
    """Merge bundled defaults with optional <cwd>/.claude/writ.json."""
    global last_load_error
    last_load_error = None

    defaults = _read_json(DEFAULTS_PATH)
    if cwd is None:
        return defaults
    cwd = Path(cwd)
    project_path = cwd / ".claude" / "writ.json"
    if not project_path.is_file():
        return defaults

    try:
        project = _read_json(project_path)
    except (json.JSONDecodeError, ValueError) as exc:
        last_load_error = f"{project_path}: {exc}"
        return defaults

    extends = project.get("extends_defaults", True)
    project_pats = project.get("patterns", []) or []
    if not extends:
        return {"patterns": project_pats}

    redefined = {p.get("name") for p in project_pats if p.get("name")}
    surviving_defaults = [
        p for p in defaults.get("patterns", []) if p.get("name") not in redefined
    ]
    return {"patterns": project_pats + surviving_defaults}


def _any_glob_matches(file_path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(file_path, g) for g in globs)


# ── Project settings at the git root ────────────────────────────────────────
# A pattern that carries a `root` key is ROOTED: its globs are read from
# <git root>/<root>/, `**` spans folders and `*` stays inside one. A pattern
# without `root` keeps the original absolute-path fnmatch semantics.

DEFAULT_ASSERT_MARKERS = r"\b(assert|expect|should|test_)\w*"
_SPEC_RE = re.compile(r"""['"`](\.{1,2}/[^'"`\s]*)['"`]""")
_WALK_SKIP = {"node_modules"}  # plus every folder whose name starts with "."


def find_git_root(file_path: str) -> Path | None:
    """The nearest folder at or above the file holding `.git` (a folder, or a file in a worktree)."""
    p = Path(os.path.abspath(file_path)).parent
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d
    return None


def load_project_config(file_path: str) -> dict | None:
    """Config from <git root>/.claude/writ.json, with `_base` set to the git root; None if absent."""
    root = find_git_root(file_path)
    if root is None or not (root / ".claude" / "writ.json").is_file():
        return None
    config = load_config(root)
    config["_base"] = str(root)
    if last_load_error:
        config["_error"] = last_load_error
    return config


def _glob_re(glob: str) -> re.Pattern:
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        elif glob[i] == "[" and "]" in glob[i + 2:]:
            end = glob.index("]", i + 2)
            body = glob[i + 1:end]
            body = "^" + body[1:] if body.startswith("!") else body
            out, i = out + "[" + body.replace("\\", "\\\\") + "]", end + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r"\Z")


def _pattern_base(pat: dict, config: dict) -> str | None:
    base = config.get("_base")
    if "root" not in pat or base is None:
        return None
    return os.path.normpath(os.path.join(base, pat.get("root") or ""))


def _rel_in(pbase: str, file_path: str) -> str | None:
    rel = os.path.relpath(os.path.abspath(file_path), pbase).replace(os.sep, "/")
    return None if rel == ".." or rel.startswith("../") else rel


def _pat_matches(pat: dict, file_path: str, key: str, config: dict) -> bool:
    globs = pat.get(key, []) or []
    pbase = _pattern_base(pat, config)
    if pbase is None:
        return _any_glob_matches(file_path, globs)
    rel = _rel_in(pbase, file_path)
    return rel is not None and any(_glob_re(g).match(rel) for g in globs)


def _matches_any_test_glob(file_path: str, config: dict) -> bool:
    for pat in config.get("patterns", []):
        if _pat_matches(pat, file_path, "test_match", config):
            return True
    return False


def match_src(file_path: str, config: dict) -> str:
    """Return the first pattern whose src_match matches, EXCLUDING test files.

    The test-exclusion check prevents src globs that greedily span path
    components (e.g. `*.go`, `*/app/code/*/Model/*.php`) from claiming a
    file that should be classified as a test.
    """
    if _matches_any_test_glob(file_path, config):
        return ""
    for pat in config.get("patterns", []):
        if _pat_matches(pat, file_path, "src_match", config):
            return pat.get("name", "")
    return ""


def match_test(file_path: str, config: dict) -> str:
    for pat in config.get("patterns", []):
        if _pat_matches(pat, file_path, "test_match", config):
            return pat.get("name", "")
    return ""


def _find_pattern(config: dict, name: str) -> dict | None:
    for pat in config.get("patterns", []):
        if pat.get("name") == name:
            return pat
    return None


def resolve_test(src_path: str, config: dict) -> str:
    """If src_path is itself a test, return it (if it exists). Else apply mirror.

    Returns empty when the computed test file does not exist on disk.
    """
    if match_test(src_path, config):
        return src_path if os.path.isfile(src_path) else ""

    name = match_src(src_path, config)
    if not name:
        return ""
    if "_base" in config:
        # Project settings: every pattern covering the file, in order, so a test the
        # earlier pattern's runner can rerun is preferred over a later pattern's.
        for pat in _src_patterns(src_path, config):
            for kind in _proof_kinds(pat):
                result = _proof(kind, pat, src_path, config,
                                re.compile(pat.get("assert_markers") or DEFAULT_ASSERT_MARKERS))
                if result:
                    return result
        return ""
    pat = _find_pattern(config, name)
    if not pat:
        return ""
    regex = pat.get("src_to_test_regex")
    template = pat.get("src_to_test_replace")
    if not regex or not template:
        return ""
    m = re.match(regex, src_path)
    if not m:
        return ""

    def _sub(token: re.Match) -> str:
        idx = int(token.group(1))
        return m.group(idx)

    result = re.sub(r"\{(\d+)\}", _sub, template)
    return result if os.path.isfile(result) else ""


def _src_patterns(src_path: str, config: dict) -> list[dict]:
    return [p for p in config.get("patterns", [])
            if _pat_matches(p, src_path, "src_match", config)]


def _proof(kind: str, pat: dict, src_path: str, config: dict, markers: re.Pattern) -> str:
    if kind == "mirror":
        return _mirror_proof(pat, src_path, config, markers)
    return _import_proof(pat, src_path, config, markers)


def _mirror_path(pat: dict, src_path: str, config: dict) -> str:
    """The test path src_to_test_regex maps src_path to; from the pattern root when rooted."""
    regex = pat.get("src_to_test_regex")
    template = pat.get("src_to_test_replace")
    if not regex or not template:
        return ""
    pbase = _pattern_base(pat, config)
    subject = _rel_in(pbase, src_path) if pbase is not None else src_path
    m = re.match(regex, subject or "")
    if not m:
        return ""

    def _sub(token: re.Match) -> str:
        return m.group(int(token.group(1))) or ""

    result = re.sub(r"\{(\d+)\}", _sub, template)
    return os.path.join(pbase, result) if pbase is not None else result


def _resolve_spec(test_dir: str, spec: str, pat: dict) -> set[str]:
    """Files a relative import specifier can name, by the pattern's import settings."""
    ext_map = pat.get("import_extensions") or {}
    known = sorted({*ext_map, *(e for exts in ext_map.values() for e in exts)})
    target = os.path.normpath(os.path.join(test_dir, spec))
    stem, ext = os.path.splitext(target)
    found = {target}
    found.update(stem + e for e in ext_map.get(ext, []))
    if not ext:
        found.update(target + e for e in known)
    for name in pat.get("import_index") or []:
        found.add(os.path.join(target, name))
        found.update(os.path.join(target, name + e) for e in known)
    return found


def _walk_roots(pbase: str, globs: list[str]) -> list[str]:
    """The literal folder in front of each glob, so the walk stays inside the test folders."""
    roots = set()
    for g in globs:
        head = []
        for part in g.split("/")[:-1]:
            if any(c in part for c in "*?["):
                break
            head.append(part)
        roots.add(os.path.join(pbase, *head))
    return sorted(roots)


def _import_proof(pat: dict, src_path: str, config: dict,
                  markers: re.Pattern | None = None) -> str:
    """A test under the pattern's test_match, with assertion markers, that imports src_path."""
    rooted = _pattern_base(pat, config)
    pbase = rooted or str(config.get("_base") or Path.cwd())
    target = os.path.abspath(src_path)
    globs = pat.get("test_match", []) or []
    test_res = [_glob_re(g) for g in globs]
    walk_roots = _walk_roots(pbase, globs) if rooted else [pbase]
    markers = markers or re.compile(pat.get("assert_markers") or DEFAULT_ASSERT_MARKERS)
    seen = set()
    for walk_root in walk_roots:
        for dirpath, dirnames, filenames in os.walk(walk_root):
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in _WALK_SKIP and not d.startswith("."))
            for fn in sorted(filenames):
                path = os.path.join(dirpath, fn)
                if path in seen:
                    continue
                if rooted:
                    rel = _rel_in(pbase, path)
                    if rel is None or not any(r.match(rel) for r in test_res):
                        continue
                elif not _any_glob_matches(path, globs):
                    continue
                seen.add(path)
                try:
                    text = Path(path).read_text(errors="replace")
                except OSError:
                    continue
                if not markers.search(text):
                    continue
                for spec in _SPEC_RE.findall(text):
                    if target in _resolve_spec(dirpath, spec, pat):
                        return path
    return ""


def find_test(src_path: str, config: dict) -> tuple[str, str]:
    """("allow"|"deny", reason) for writing src_path, from a project config's patterns."""
    target = os.path.abspath(src_path)
    if config.get("_error"):
        return ("deny", f"ENF-PROC-TDD-001: .claude/writ.json could not be read, so the "
                        f"test-first check cannot run: {config['_error']}")
    shown = os.path.relpath(target, config.get("_base") or os.getcwd())
    for pat in config.get("patterns", []):
        if _pat_matches(pat, target, "test_match", config):
            return ("allow", f"test file (pattern '{pat.get('name', '')}'), not gated")
    pats = _src_patterns(target, config)
    if not pats:
        return ("allow", f"'{shown}' is not a source file under any .claude/writ.json pattern")
    for pat in pats:
        if _pat_matches(pat, target, "exempt", config):
            return ("allow", f"'{shown}' is exempt by pattern '{pat.get('name', '')}'")
    wanted = []
    for pat in pats:
        name = pat.get("name", "")
        markers = re.compile(pat.get("assert_markers") or DEFAULT_ASSERT_MARKERS)
        for kind in _proof_kinds(pat):
            test = _proof(kind, pat, target, config, markers)
            if test:
                return ("allow", f"proved by {test} (pattern '{name}', proof {kind})")
            if kind == "mirror":
                expected = _mirror_path(pat, target, config)
                shown_expected = os.path.relpath(expected, config.get("_base") or os.getcwd()) \
                    if expected else "(no src_to_test_regex match)"
                wanted.append(f"a test file with assertions at {shown_expected} (pattern '{name}')")
            else:
                where = ", ".join(os.path.join(pat.get("root") or "", g)
                                  for g in pat.get("test_match", []))
                wanted.append(f"a test with assertions that imports it, in {where} "
                              f"(pattern '{name}')")
    return ("deny", f"ENF-PROC-TDD-001: writing '{shown}' requires {' or '.join(wanted)}.")


def _proof_kinds(pat: dict) -> list[str]:
    """The pattern's proof setting as a list: "mirror" (the default), "import", or both."""
    proof = pat.get("proof") or "mirror"
    return list(proof) if isinstance(proof, list) else [proof]


def _mirror_proof(pat: dict, src_path: str, config: dict, markers: re.Pattern) -> str:
    """The mirrored test path when it exists and has assertion markers, else empty."""
    expected = _mirror_path(pat, src_path, config)
    if not expected or not os.path.isfile(expected):
        return ""
    try:
        return expected if markers.search(Path(expected).read_text(errors="replace")) else ""
    except OSError:
        return ""


# PHPUnit cache root. /tmp because a Magento checkout's own directory is often not
# writable by the runner, which is why the shared path existed in the first place.
_PHPUNIT_CACHE_ROOT = "/tmp/writ-phpunit-cache"
_SESSION_CACHE_TOKEN = "{session_cache}"
# Session ids reach this from a hook payload, and the result becomes a filesystem
# path, so anything outside this alphabet is rejected rather than sanitized
# (SEC-INJ-PATH-001): a rejected id falls back to the shared root, which is the
# previous behaviour, instead of building a path from attacker-shaped input.
_SAFE_SESSION = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _substitute_session_cache(cmd: str, session_id: str) -> str:
    """Replace `{session_cache}` in `cmd`; a command without it is untouched."""
    if _SESSION_CACHE_TOKEN not in cmd:
        return cmd
    return cmd.replace(_SESSION_CACHE_TOKEN, _session_cache_dir(session_id))


def _session_cache_dir(session_id: str) -> str:
    """The cache directory for `session_id`, or the shared root when there is none.

    WHY A SHARED FALLBACK IS ACCEPTABLE HERE. Every session pointing at one cache
    directory is the defect this replaces, and an empty id leaves that defect in
    place for that one call. It is still the right trade: a test runner must never
    fail to run for want of a cache path, and PHPUnit already runs with
    --do-not-cache-result so the shared state is scratch rather than results.
    """
    if session_id and _SAFE_SESSION.match(session_id):
        return f"{_PHPUNIT_CACHE_ROOT}/{session_id}"
    return _PHPUNIT_CACHE_ROOT


def runner_for(
    test_path: str,
    config: dict,
    cwd: Path | str | None = None,
    session_id: str = "",
) -> tuple[str, str]:
    """Return (command, config_file_or_empty) for the runner that owns this test.

    `{session_cache}` in a runner_command is substituted with a per-session cache
    directory. A command without the token is returned byte-identical.
    """
    name = match_test(test_path, config)
    if not name:
        return ("", "")
    pat = _find_pattern(config, name)
    if not pat:
        return ("", "")
    cmd = _substitute_session_cache(pat.get("runner_command", ""), session_id)
    pbase = _pattern_base(pat, config)
    if pbase is not None and cmd:
        cmd = "cd '" + pbase.replace("'", "'\\''") + "' && " + cmd
    cfg_rel = pat.get("runner_config_file", "") or ""
    cfg_abs = ""
    if cfg_rel:
        base = Path(pbase) if pbase is not None else (Path(cwd) if cwd else Path.cwd())
        candidate = base / cfg_rel
        if candidate.is_file():
            cfg_abs = str(candidate)
    return (cmd, cfg_abs)


# ── CLI dispatch ────────────────────────────────────────────────────────────


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ms = sub.add_parser("match-src")
    p_ms.add_argument("file")
    p_mt = sub.add_parser("match-test")
    p_mt.add_argument("file")
    p_rt = sub.add_parser("resolve-test")
    p_rt.add_argument("file")
    p_rf = sub.add_parser("runner-for")
    p_rf.add_argument("file")
    p_rf.add_argument("--session", default="",
                      help="session id, for the per-session PHPUnit cache directory")

    p_ft = sub.add_parser("find-test")
    p_ft.add_argument("file")

    args = ap.parse_args(argv)
    cwd = Path.cwd()
    project = load_project_config(args.file)
    config = project if project is not None else load_config(cwd)

    if args.cmd == "find-test":
        writ_dir = os.environ.get("WRIT_DIR_ABS", "").rstrip("/")
        inside_writ = writ_dir and os.path.abspath(args.file).startswith(writ_dir + os.sep)
        if project is not None and not inside_writ:
            decision, reason = find_test(args.file, project)
            print(decision)
            print(reason)
    elif args.cmd == "match-src":
        print(match_src(args.file, config))
    elif args.cmd == "match-test":
        print(match_test(args.file, config))
    elif args.cmd == "resolve-test":
        print(resolve_test(args.file, config))
    elif args.cmd == "runner-for":
        cmd, cfg = runner_for(args.file, config, cwd, session_id=args.session)
        print(cmd)
        print(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
