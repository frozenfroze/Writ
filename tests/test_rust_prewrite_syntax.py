"""Rust pre-write check reads the proposed file only (ENF-POST-007).

Proves that pre-validate-file.sh judges a .rs write by the syntax of the PROPOSED
content (rustfmt on that text alone, like ESLint for JavaScript), so a crate that does
not compile on disk can no longer lock out the writes that would repair it, while
validate-file.sh still runs the full `cargo check` after the write. A pass means
broken syntax is refused before it lands and compile errors are reported after it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PRE = REPO / "hooks" / "scripts" / "pre-validate-file.sh"
POST = REPO / "hooks" / "scripts" / "validate-file.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None or shutil.which("rustfmt") is None,
    reason="needs cargo and rustfmt",
)


def _crate(tmp_path: Path, lib: str) -> Path:
    root = tmp_path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "probe"\nversion = "0.1.0"\nedition = "2021"\n')
    (root / "src" / "lib.rs").write_text(lib)
    return root


def _env(tmp_path: Path) -> dict:
    env = os.environ.copy()
    env["WRIT_CACHE_DIR"] = str(tmp_path / "cache")
    env["WRIT_LOG_ROOT"] = str(tmp_path / "logs")
    env["WRIT_FRICTION_LOG"] = str(tmp_path / "friction.log")
    env["WRIT_NO_AUTOSTART"] = "1"
    return env


def _pre(tmp_path: Path, target: Path, content: str) -> dict | None:
    envelope = {"session_id": "rust-pre", "tool_name": "Write",
                "tool_input": {"file_path": str(target), "content": content}}
    p = subprocess.run(["bash", str(PRE)], input=json.dumps(envelope), cwd=str(tmp_path),
                       env=_env(tmp_path), capture_output=True, text=True, timeout=300)
    out = p.stdout.strip()
    return json.loads(out).get("hookSpecificOutput") if out else None


# Before the write: only the proposed file's syntax is judged, never the crate on disk.
class TestPreWriteSyntaxOnly:
    def test_module_named_by_lib_rs_can_be_created(self, tmp_path: Path):
        root = _crate(tmp_path, "pub mod executor;\npub mod program;\n")
        out = _pre(tmp_path, root / "src" / "executor.rs", "pub fn run() -> u32 { 1 }\n")
        assert out is None, out

    def test_edit_allowed_while_another_file_breaks_the_crate(self, tmp_path: Path):
        root = _crate(tmp_path, "pub mod program;\npub fn f() -> u32 { missing() }\n")
        (root / "src" / "program.rs").write_text("pub fn p() {}\n")
        out = _pre(tmp_path, root / "src" / "program.rs",
                   "use std::collections::HashMap;\npub fn p() -> HashMap<u8, u8> { HashMap::new() }\n")
        assert out is None, out

    def test_proposed_syntax_error_is_refused(self, tmp_path: Path):
        root = _crate(tmp_path, "pub fn f() {}\n")
        out = _pre(tmp_path, root / "src" / "lib.rs", "pub fn f( {\n")
        assert out is not None and out.get("permissionDecision") == "deny"
        assert "ENF-POST-007" in out.get("permissionDecisionReason", "")
        assert "rustfmt" in out.get("permissionDecisionReason", "")


# After the write: the full compile check still runs on the crate as written.
class TestPostWriteCompileCheck:
    def test_compile_error_is_reported_after_the_write(self, tmp_path: Path):
        root = _crate(tmp_path, "pub fn f() -> u32 { missing() }\n")
        envelope = {"session_id": "rust-post", "tool_name": "Write",
                    "tool_input": {"file_path": str(root / "src" / "lib.rs")},
                    "tool_response": {"success": True}}
        p = subprocess.run(["bash", str(POST)], input=json.dumps(envelope), cwd=str(tmp_path),
                           env=_env(tmp_path), capture_output=True, text=True, timeout=300)
        assert "cargo-check" in (p.stdout + p.stderr)
