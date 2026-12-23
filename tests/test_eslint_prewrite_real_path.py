"""ESLint pre-write check lints the proposed text under its real path (ENF-POST-007).

Proves that pre-validate-file.sh judges a JavaScript or TypeScript write with the
project's own ESLint config, wherever the shell sits, and refuses only code that does
not parse, while validate-file.sh still reports every lint error after the write. A pass
means valid code is never refused for the temp copy's location and broken syntax never lands.

ESLint is a stand-in here, so the suite needs no Node packages. It copies the one trait
that matters: config is chosen by the linted file's path, so a file outside the project
gets no parser settings and `const` fails to parse.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PRE = REPO / "hooks" / "scripts" / "pre-validate-file.sh"
POST = REPO / "hooks" / "scripts" / "validate-file.sh"

FAKE_ESLINT = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
root = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
if "--stdin" in args:
    path, text = args[args.index("--stdin-filename") + 1], sys.stdin.read()
else:
    path = next(a for a in args if not a.startswith("--"))
    text = open(path).read()
def fatal(message):
    return {"ruleId": None, "fatal": True, "severity": 2, "line": 1, "message": message}
if not os.path.realpath(path).startswith(root + os.sep):
    messages = [fatal("Parsing error: The keyword 'const' is reserved")] if "const" in text else []
elif "const (" in text:
    messages = [fatal("Parsing error: Binding name expected")]
elif "unused" in text:
    messages = [{"ruleId": "no-unused-vars", "severity": 2, "line": 1, "message": "unused is never used"}]
else:
    messages = []
print(json.dumps([{"filePath": path, "messages": messages}]))
sys.exit(1 if messages else 0)
'''


@pytest.fixture
def project(tmp_path: Path) -> Path:
    # A space in the path, as in a real workspace.
    root = tmp_path / "my project"
    (root / "node_modules" / ".bin").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "package.json").write_text("{}\n")
    eslint = root / "node_modules" / ".bin" / "eslint"
    eslint.write_text(FAKE_ESLINT)
    eslint.chmod(0o755)
    return root


def _run(hook: Path, tmp_path: Path, cwd: Path, envelope: dict) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["WRIT_CACHE_DIR"] = str(tmp_path / "cache")
    env["WRIT_LOG_ROOT"] = str(tmp_path / "logs")
    env["WRIT_FRICTION_LOG"] = str(tmp_path / "friction.log")
    env["WRIT_NO_AUTOSTART"] = "1"
    return subprocess.run(["bash", str(hook)], input=json.dumps(envelope), cwd=str(cwd),
                          env=env, capture_output=True, text=True, timeout=60)


def _pre(tmp_path: Path, cwd: Path, target: Path, tool_input: dict) -> dict | None:
    tool = "Edit" if "old_string" in tool_input else "Write"
    p = _run(PRE, tmp_path, cwd, {"session_id": "eslint-pre", "tool_name": tool,
                                  "tool_input": {"file_path": str(target), **tool_input}})
    out = p.stdout.strip()
    return json.loads(out).get("hookSpecificOutput") if out else None


# Before the write: the project's config applies, and only a parse error refuses.
class TestPreWrite:
    @pytest.mark.parametrize("name", ["a.js", "a.jsx", "a.ts", "a.tsx"])
    @pytest.mark.parametrize("inside", [True, False], ids=["shell-in-project", "shell-outside"])
    def test_valid_new_file_is_allowed(self, tmp_path: Path, project: Path, name: str, inside: bool):
        cwd = project if inside else tmp_path
        assert _pre(tmp_path, cwd, project / "src" / name, {"content": "const a = 1;\n"}) is None

    def test_valid_edit_of_an_existing_file_is_allowed(self, tmp_path: Path, project: Path):
        target = project / "src" / "a.js"
        target.write_text("const a = 1;\n")
        assert _pre(tmp_path, project, target, {"old_string": "1", "new_string": "2"}) is None

    @pytest.mark.parametrize("inside", [True, False], ids=["shell-in-project", "shell-outside"])
    def test_syntax_error_is_refused(self, tmp_path: Path, project: Path, inside: bool):
        cwd = project if inside else tmp_path
        out = _pre(tmp_path, cwd, project / "src" / "a.js", {"content": "const (\n"})
        assert out is not None and out["permissionDecision"] == "deny"
        assert "ENF-POST-007" in out["permissionDecisionReason"]
        assert "Binding name expected" in out["permissionDecisionReason"]

    def test_lint_rule_error_does_not_refuse(self, tmp_path: Path, project: Path):
        assert _pre(tmp_path, project, project / "src" / "a.js", {"content": "const unused = 1;\n"}) is None


# After the write: the full lint still reports rule errors.
class TestPostWrite:
    def test_lint_rule_error_is_reported(self, tmp_path: Path, project: Path):
        target = project / "src" / "a.js"
        target.write_text("const unused = 1;\n")
        p = _run(POST, tmp_path, project, {"session_id": "eslint-post", "tool_name": "Write",
                                           "tool_input": {"file_path": str(target)},
                                           "tool_response": {"success": True}})
        assert p.returncode == 1
        assert "no-unused-vars" in p.stdout + p.stderr
