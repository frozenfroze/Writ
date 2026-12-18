"""Test-first gate driven by the project's own .claude/writ.json (ENF-PROC-TDD-001).

Proves that validate-test-file.sh, through bin/lib/test_paths.py, reads the
.claude/writ.json at the git root of the file being written and decides from its
patterns alone: which files are source, which are tests, which are exempt, and
what proves a source file (a mirrored test path, or a test that imports it). No
folder name, file type or test library is assumed by the code. A pass means any
project layout (single app, monorepo, tests beside the source or apart) can be
gated by settings, and projects with no writ.json keep Writ's built-in behaviour.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEST_PATHS = REPO / "bin" / "lib" / "test_paths.py"
GATE_SH = REPO / "hooks" / "scripts" / "validate-test-file.sh"
HELPER = REPO / "bin" / "lib" / "writ-session.py"
FLUSH = REPO / "bin" / "lib" / "writ-flush-events.py"

VITEST_MARKERS = r"\bexpect\("

API_PATTERN = {
    "name": "api",
    "root": "apps/api",
    "src_match": ["src/**/*.ts"],
    "test_match": ["test/unit/**/*.test.ts", "test/integration/**/*.test.ts"],
    "exempt": ["src/generated/**"],
    "proof": "import",
    "assert_markers": VITEST_MARKERS,
    "import_extensions": {".js": [".ts", ".tsx"]},
    "runner_command": "yarn -s vitest run --config vitest.config.ts",
}

CMS_PATTERN = {
    "name": "cms",
    "root": "apps/cms",
    "src_match": ["src/**/*.ts", "src/**/*.tsx"],
    "test_match": ["src/**/*.test.ts", "src/**/*.test.tsx"],
    "proof": "import",
    "assert_markers": VITEST_MARKERS,
    "import_extensions": {".js": [".ts", ".tsx"]},
    "runner_command": "yarn -s vitest run --config vitest.config.ts",
}


def _write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _repo(tmp_path: Path, patterns: list[dict] | None, *, git_file: bool = False) -> Path:
    """A throwaway git root. git_file makes `.git` a file, as in a worktree."""
    root = tmp_path / "repo"
    root.mkdir()
    if git_file:
        _write(root / ".git", "gitdir: /elsewhere/.git/worktrees/x\n")
    else:
        (root / ".git").mkdir()
    if patterns is not None:
        _write(root / ".claude" / "writ.json",
               json.dumps({"extends_defaults": False, "patterns": patterns}))
    return root


def _find_test(file_path: Path, cwd: Path) -> list[str]:
    """Run `test_paths.py find-test`; returns its output lines ([] when it defers)."""
    p = subprocess.run([sys.executable, str(TEST_PATHS), "find-test", str(file_path)],
                       cwd=str(cwd), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return [ln for ln in p.stdout.splitlines() if ln.strip()]


def _cli(cmd: str, file_path: Path, cwd: Path) -> list[str]:
    p = subprocess.run([sys.executable, str(TEST_PATHS), cmd, str(file_path)],
                       cwd=str(cwd), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return p.stdout.splitlines()


# Which files are source, tests or exempt comes only from the pattern's globs, read
# from the pattern's root under the git root.
class TestPatternClassification:
    def test_source_directly_under_src_matches_double_star(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/app.ts", "export {}\n")
        out = _find_test(src, tmp_path)
        assert out and out[0] == "deny"

    def test_file_outside_every_pattern_root_is_not_gated(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        other = _write(root / "packages/lib/src/x.ts", "export {}\n")
        out = _find_test(other, tmp_path)
        assert out and out[0] == "allow"
        assert "not a source file" in out[1]

    def test_file_matching_test_match_is_not_gated(self, tmp_path: Path):
        root = _repo(tmp_path, [CMS_PATTERN])
        test = _write(root / "apps/cms/src/form/field.test.tsx", "expect(1)\n")
        out = _find_test(test, tmp_path)
        assert out and out[0] == "allow"
        assert "test file" in out[1]

    def test_exempt_file_is_not_gated(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        gen = _write(root / "apps/api/src/generated/client.ts", "export {}\n")
        out = _find_test(gen, tmp_path)
        assert out and out[0] == "allow"
        assert "exempt" in out[1]

    def test_spec_named_file_is_source_when_test_match_does_not_cover_it(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        f = _write(root / "apps/api/src/thing.spec.ts", "export {}\n")
        out = _find_test(f, tmp_path)
        assert out and out[0] == "deny"


# proof "import": a test under the pattern's test_match proves a source file by
# importing it through a relative path, mapped by import_extensions.
class TestImportProof:
    def test_test_importing_the_file_allows_and_is_named(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/domains/menu/menu.service.ts", "export {}\n")
        test = _write(root / "apps/api/test/integration/menu.test.ts",
                      "import { x } from '../../src/domains/menu/menu.service.js';\n"
                      "expect(x).toBe(1);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "allow"
        assert str(test) in out[1]

    def test_dynamic_or_mocked_relative_import_counts(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/platform/kernel/transaction.ts", "export {}\n")
        _write(root / "apps/api/test/unit/tx.test.ts",
               "const m = await import('../../src/platform/kernel/transaction.js');\n"
               "expect(m).toBeDefined();\n")
        assert _find_test(src, tmp_path)[0] == "allow"

    def test_cms_test_beside_the_file_proves_it(self, tmp_path: Path):
        root = _repo(tmp_path, [CMS_PATTERN])
        src = _write(root / "apps/cms/src/settings/SettingsPage.tsx", "export {}\n")
        _write(root / "apps/cms/src/settings/SettingsPage.test.tsx",
               "import { SettingsPage } from './SettingsPage.js';\nexpect(SettingsPage);\n")
        assert _find_test(src, tmp_path)[0] == "allow"

    def test_test_without_assertion_markers_does_not_prove(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/a.ts", "export {}\n")
        _write(root / "apps/api/test/unit/a.test.ts", "import '../../src/a.js';\nassert(true);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "deny"

    def test_no_importing_test_denies_and_names_file_and_pattern(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/b.ts", "export {}\n")
        _write(root / "apps/api/test/unit/other.test.ts",
               "import '../../src/other.js';\nexpect(1);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "deny"
        assert "ENF-PROC-TDD-001" in out[1]
        assert "apps/api/src/b.ts" in out[1]
        assert "api" in out[1]

    def test_folder_index_import_does_not_prove_a_file_by_default(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/platform/access/role.ts", "export {}\n")
        _write(root / "apps/api/src/platform/access/index.ts", "export * from './role.js';\n")
        _write(root / "apps/api/test/unit/access.test.ts",
               "import { r } from '../../src/platform/access/index.js';\nexpect(r);\n")
        assert _find_test(src, tmp_path)[0] == "deny"

    def test_folder_import_proves_the_index_file_when_import_index_is_set(self, tmp_path: Path):
        pattern = dict(API_PATTERN, import_index=["index"])
        root = _repo(tmp_path, [pattern])
        index = _write(root / "apps/api/src/platform/access/index.ts", "export {}\n")
        _write(root / "apps/api/test/unit/access.test.ts",
               "import { r } from '../../src/platform/access';\nexpect(r);\n")
        assert _find_test(index, tmp_path)[0] == "allow"

    def test_extension_mapping_comes_only_from_settings(self, tmp_path: Path):
        pattern = {k: v for k, v in API_PATTERN.items() if k != "import_extensions"}
        root = _repo(tmp_path, [pattern])
        src = _write(root / "apps/api/src/c.ts", "export {}\n")
        _write(root / "apps/api/test/unit/c.test.ts", "import '../../src/c.js';\nexpect(1);\n")
        assert _find_test(src, tmp_path)[0] == "deny"


# proof "mirror": src_to_test_regex maps the path from the pattern root to its test.
class TestMirrorProof:
    PATTERN = {
        "name": "lib",
        "root": "",
        "src_match": ["lib/**/*.py"],
        "test_match": ["spec/**/test_*.py"],
        "proof": "mirror",
        "src_to_test_regex": r"^lib/(.*/)?([^/]+)\.py$",
        "src_to_test_replace": "spec/{1}test_{2}.py",
        "runner_command": "pytest -q",
    }

    def test_mirrored_test_with_markers_allows(self, tmp_path: Path):
        root = _repo(tmp_path, [self.PATTERN])
        src = _write(root / "lib/pkg/mod.py", "x = 1\n")
        _write(root / "spec/pkg/test_mod.py", "def test_x():\n    assert True\n")
        assert _find_test(src, tmp_path)[0] == "allow"

    def test_missing_mirrored_test_denies_and_names_expected_path(self, tmp_path: Path):
        root = _repo(tmp_path, [self.PATTERN])
        src = _write(root / "lib/pkg/mod.py", "x = 1\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "deny"
        assert "spec/pkg/test_mod.py" in out[1]


# proof as a list: any one listed kind proves the file (a same-name test, or an import).
class TestCombinedProof:
    PATTERN = dict(CMS_PATTERN, proof=["mirror", "import"],
                   src_to_test_regex=r"^(.*)\.(tsx?)$", src_to_test_replace="{1}.test.{2}")

    def test_same_name_test_that_does_not_import_the_file_proves_it(self, tmp_path: Path):
        root = _repo(tmp_path, [self.PATTERN])
        src = _write(root / "apps/cms/src/settings/SettingsPage.tsx", "export {}\n")
        _write(root / "apps/cms/src/settings/SettingsPage.test.tsx",
               "import { renderApp } from '../test/render.js';\nexpect(renderApp);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "allow"
        assert "mirror" in out[1]

    def test_importing_test_proves_a_file_with_no_same_name_test(self, tmp_path: Path):
        root = _repo(tmp_path, [self.PATTERN])
        src = _write(root / "apps/cms/src/form/field-errors.ts", "export {}\n")
        _write(root / "apps/cms/src/form/Form.test.tsx",
               "import { e } from './field-errors.js';\nexpect(e);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "allow"
        assert "import" in out[1]

    def test_neither_proof_denies_and_names_both(self, tmp_path: Path):
        root = _repo(tmp_path, [self.PATTERN])
        src = _write(root / "apps/cms/src/shell/Nav.tsx", "export {}\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "deny"
        assert "apps/cms/src/shell/Nav.test.tsx" in out[1]
        assert "imports it" in out[1]


# Review fixes: rules of the settings that were unproven or wrong in the first cut.
class TestSettingsEdges:
    def test_default_markers_apply_when_assert_markers_is_absent(self, tmp_path: Path):
        pattern = {k: v for k, v in API_PATTERN.items() if k != "assert_markers"}
        root = _repo(tmp_path, [pattern])
        src = _write(root / "apps/api/src/k.ts", "export {}\n")
        _write(root / "apps/api/test/unit/k.test.ts", "import '../../src/k.js';\nassert(true);\n")
        assert _find_test(src, tmp_path)[0] == "allow"

    def test_unrooted_pattern_matches_absolute_paths_for_import_proof(self, tmp_path: Path):
        pattern = {"name": "py", "src_match": ["*/src/*.py"], "test_match": ["*/tests/*.py"],
                   "proof": "import"}
        root = _repo(tmp_path, [pattern])
        src = _write(root / "src/mod.py", "x = 1\n")
        _write(root / "tests/check.py", "load('../src/mod.py')\nassert True\n")
        assert _find_test(src, tmp_path)[0] == "allow"

    def test_invalid_writ_json_denies_and_names_the_error(self, tmp_path: Path):
        root = _repo(tmp_path, None)
        _write(root / ".claude" / "writ.json", "{ not json")
        src = _write(root / "apps/api/src/l.ts", "export {}\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "deny"
        assert "writ.json" in out[1]

    def test_files_inside_writ_itself_are_left_to_the_builtin_rule(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/m.ts", "export {}\n")
        p = subprocess.run([sys.executable, str(TEST_PATHS), "find-test", str(src)],
                           cwd=str(tmp_path), capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, WRIT_DIR_ABS=str(root)))
        assert p.returncode == 0 and p.stdout.strip() == ""

    def test_bracket_class_in_a_glob_matches(self, tmp_path: Path):
        pattern = dict(API_PATTERN, src_match=["src/[ab].ts"])
        root = _repo(tmp_path, [pattern])
        src = _write(root / "apps/api/src/a.ts", "export {}\n")
        assert _find_test(src, tmp_path)[0] == "deny"

    def test_dot_folders_are_not_searched_for_tests(self, tmp_path: Path):
        pattern = dict(API_PATTERN, test_match=["**/*.test.ts"])
        root = _repo(tmp_path, [pattern])
        src = _write(root / "apps/api/src/n.ts", "export {}\n")
        _write(root / "apps/api/.cache/n.test.ts", "import '../src/n.js';\nexpect(1);\n")
        assert _find_test(src, tmp_path)[0] == "deny"


# Split patterns over one source folder: any pattern whose src_match covers the file can
# prove it, and only a pattern with a runner_command has its tests rerun at end of turn.
class TestSplitPatterns:
    UNIT = dict(API_PATTERN, name="api-unit", test_match=["test/unit/**/*.test.ts"])
    INTEGRATION = {k: v for k, v in dict(API_PATTERN, name="api-integration",
                   test_match=["test/integration/**/*.test.ts"]).items()
                   if k != "runner_command"}

    def test_a_later_pattern_can_prove_the_file(self, tmp_path: Path):
        root = _repo(tmp_path, [self.UNIT, self.INTEGRATION])
        src = _write(root / "apps/api/src/o.ts", "export {}\n")
        test = _write(root / "apps/api/test/integration/o.test.ts",
                      "import '../../src/o.js';\nexpect(1);\n")
        out = _find_test(src, tmp_path)
        assert out[0] == "allow"
        assert str(test) in out[1] and "api-integration" in out[1]

    def test_resolve_test_prefers_the_earlier_pattern(self, tmp_path: Path):
        root = _repo(tmp_path, [self.UNIT, self.INTEGRATION])
        src = _write(root / "apps/api/src/p.ts", "export {}\n")
        _write(root / "apps/api/test/integration/a.test.ts", "import '../../src/p.js';\nexpect(1);\n")
        unit = _write(root / "apps/api/test/unit/z.test.ts", "import '../../src/p.js';\nexpect(1);\n")
        assert _cli("resolve-test", src, tmp_path)[0] == str(unit)

    def test_a_pattern_without_runner_command_is_not_rerun(self, tmp_path: Path):
        root = _repo(tmp_path, [self.UNIT, self.INTEGRATION])
        test = _write(root / "apps/api/test/integration/q.test.ts", "expect(1)\n")
        assert _cli("runner-for", test, tmp_path)[0] == ""

    def test_runner_config_file_is_found_in_the_pattern_root(self, tmp_path: Path):
        pattern = dict(API_PATTERN, runner_config_file="vitest.config.ts")
        root = _repo(tmp_path, [pattern])
        cfg = _write(root / "apps/api/vitest.config.ts", "export default {}\n")
        test = _write(root / "apps/api/test/unit/q.test.ts", "expect(1)\n")
        assert _cli("runner-for", test, tmp_path)[1] == str(cfg)


# Where the settings come from: the git root of the file, never the shell's folder.
class TestSettingsLocation:
    def test_settings_found_from_a_worktree_whose_git_is_a_file(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN], git_file=True)
        src = _write(root / "apps/api/src/d.ts", "export {}\n")
        assert _find_test(src, root / "apps" / "api")[0] == "deny"

    def test_no_writ_json_at_git_root_defers_to_builtin_behaviour(self, tmp_path: Path):
        root = _repo(tmp_path, None)
        src = _write(root / "apps/api/src/e.ts", "export {}\n")
        assert _find_test(src, root) == []


# The Stop-hook helpers (resolve-test, runner-for) follow the same settings, so the
# test that proves a file is the one re-run, in the pattern's own folder.
class TestPendingTestHelpers:
    def test_resolve_test_returns_the_importing_test(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        src = _write(root / "apps/api/src/f.ts", "export {}\n")
        test = _write(root / "apps/api/test/unit/f.test.ts",
                      "import '../../src/f.js';\nexpect(1);\n")
        assert _cli("resolve-test", src, tmp_path)[0] == str(test)

    def test_runner_for_runs_in_the_pattern_root(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        test = _write(root / "apps/api/test/unit/g.test.ts", "expect(1)\n")
        cmd = _cli("runner-for", test, tmp_path)[0]
        assert cmd.startswith(f"cd '{root / 'apps' / 'api'}' && ")
        assert cmd.endswith("yarn -s vitest run --config vitest.config.ts")


# The live hook: same deny JSON, same gate name and audit rows as Writ's own gate.
class TestHookEndToEnd:
    def _env(self, tmp_path: Path) -> dict:
        env = os.environ.copy()
        env["WRIT_CACHE_DIR"] = str(tmp_path / "cache")
        env["WRIT_LOG_ROOT"] = str(tmp_path / "logs")
        env["WRIT_FRICTION_LOG"] = str(tmp_path / "friction.log")
        env["WRIT_NO_AUTOSTART"] = "1"
        (tmp_path / "cache").mkdir(parents=True, exist_ok=True)
        return env

    def _work_session(self, tmp_path: Path) -> str:
        sid = f"tfc-{uuid.uuid4().hex[:8]}"
        subprocess.run([sys.executable, str(HELPER), "mode", "set", "work", sid],
                       env=self._env(tmp_path), check=True, capture_output=True, text=True,
                       timeout=60)
        return sid

    def _run(self, tmp_path: Path, sid: str, target: Path, cwd: Path) -> dict | None:
        envelope = {"session_id": sid, "tool_name": "Write",
                    "tool_input": {"file_path": str(target)}}
        p = subprocess.run(["bash", str(GATE_SH)], input=json.dumps(envelope), cwd=str(cwd),
                           env=self._env(tmp_path), capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr
        out = p.stdout.strip()
        return json.loads(out).get("hookSpecificOutput") if out else None

    def _gate_rows(self, tmp_path: Path, sid: str) -> list[dict]:
        subprocess.run([sys.executable, str(FLUSH), sid], env=self._env(tmp_path),
                       capture_output=True, text=True, timeout=60)
        log = tmp_path / "friction.log"
        rows = [json.loads(ln) for ln in log.read_text().splitlines() if ln.strip()] \
            if log.exists() else []
        return [r for r in rows if r.get("event") == "gate_decision"
                and r.get("gate") == "test-first"]

    def test_untested_source_is_denied_and_logged_from_any_shell_folder(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        sid = self._work_session(tmp_path)
        src = root / "apps/api/src/h.ts"
        out = self._run(tmp_path, sid, src, cwd=tmp_path)
        assert out is not None and out.get("permissionDecision") == "deny"
        assert "ENF-PROC-TDD-001" in out.get("permissionDecisionReason", "")
        rows = self._gate_rows(tmp_path, sid)
        assert any(r["decision"] == "deny" and r["target"] == str(src) for r in rows)

    def test_tested_source_is_allowed_and_the_proving_test_is_logged(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        sid = self._work_session(tmp_path)
        src = root / "apps/api/src/i.ts"
        test = _write(root / "apps/api/test/unit/i.test.ts",
                      "import '../../src/i.js';\nexpect(1);\n")
        out = self._run(tmp_path, sid, src, cwd=root / "apps" / "api")
        assert out is None
        rows = self._gate_rows(tmp_path, sid)
        assert any(r["decision"] == "allow" and str(test) in r["reason"] for r in rows)

    def test_helper_crash_denies_with_the_error(self, tmp_path: Path):
        root = _repo(tmp_path, [dict(API_PATTERN, assert_markers="(unclosed")])
        sid = self._work_session(tmp_path)
        out = self._run(tmp_path, sid, root / "apps/api/src/r.ts", cwd=root)
        assert out is not None and out.get("permissionDecision") == "deny"
        assert "could not run" in out.get("permissionDecisionReason", "")

    def test_manual_test_grant_admits_before_the_settings_are_read(self, tmp_path: Path):
        root = _repo(tmp_path, [API_PATTERN])
        sid = self._work_session(tmp_path)
        grant = REPO / "bin" / "lib" / "manual_test_grant.py"
        subprocess.run([sys.executable, str(grant), "mint", sid, "manual test approved"],
                       env=self._env(tmp_path), check=True, capture_output=True, text=True)
        assert self._run(tmp_path, sid, root / "apps/api/src/s.ts", cwd=root) is None

    def test_project_without_writ_json_keeps_builtin_src_rule(self, tmp_path: Path):
        root = _repo(tmp_path, None)
        sid = self._work_session(tmp_path)
        out = self._run(tmp_path, sid, root / "src" / "j.py", cwd=root)
        assert out is not None and out.get("permissionDecision") == "deny"
