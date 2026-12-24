"""The folders outside a project that Work mode may write with no `## Files` entry.

Rule: docs/adr/ADR-project-write-boundary.md.
Checks: which writes to Claude Code's temp folder, the memory folders and the shared
feature plan folders are allowed, and that every other out-of-project write stays refused.
A pass means: an agent can use its scratchpad, its memory and the workspace's shared plans
without a declaration, and no link or `..` carries that permission anywhere else.

Everything is built under `tmp_path`. Zones are stamped into the cache, never read from the
environment, and the OS zone is stamped empty unless a test is about it, so an allow can
only come from the folder under test. Memory folders are derived with the production
function except where a test is about the folder's name. Before approval the exclusion list
matches any `.md` below a `.claude` folder, so each test picks its file type by the arm it
means to reach.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SESSION_ID_FOLDER = "b8da0577-4e8e-4410-a9a1-f490b4df4f3f"
BOUNDARY = "ENF-PROJECT-BOUNDARY"
PLAN_GATE = "ENF-GATE-PLAN"
NO_DECLARATION = "need no declaration"

# The tag an undeclared `.py` or `.json` write is refused with in each approval state.
REFUSAL_BY_STATE = [("unapproved", PLAN_GATE), ("approved", BOUNDARY)]


# --------------------------------------------------------------------------------- #
# Helpers.
# --------------------------------------------------------------------------------- #


def _feature(module: str, name: str):
    """A function this feature adds, looked up at call time so its absence fails one test
    and never the collection."""
    import importlib
    found = getattr(importlib.import_module(f"writ.session.{module}"), name, None)
    if found is None:
        pytest.fail(f"writ.session.{module}.{name} does not exist yet")
    return found


def _project(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / ".git").mkdir()
    return path


def _memory_dir(root: Path, home: Path) -> Path:
    """`root`'s memory folder as production derives it. Not created."""
    from writ.session.locators import _project_transcript_dir
    return _project_transcript_dir(os.path.realpath(str(root)), home / ".claude") / "memory"


def _dashed(root: Path) -> str:
    """The folder name Claude Code uses, computed here on purpose: a test that asks the
    production function for it cannot see that function being wrong."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(root)))


def _cache(state: str, root: Path, *, os_zone: object = "", claude_temp: object = "") -> dict:
    """A main session's cache in one approval state. The approvals are bound to "no plan.md
    at all" (None on both sides), so only the drifted state disagrees with the disk."""
    approvals = {
        "unapproved": (None, {}),
        "skeletons_pending": ("testing", {"phase-a": None}),
        "approved": ("implementation", {"phase-a": None, "test-skeletons": None}),
        "drifted": ("implementation", {"phase-a": "stale", "test-skeletons": "stale"}),
    }
    phase, bound = approvals[state]
    return {
        "mode": "work", "current_phase": phase, "gates_approved": list(bound),
        "gates_approved_plan": bound, "project_root": str(root),
        "scratch_zone": str(os_zone), "claude_temp_zone": str(claude_temp),
        "is_subagent": False,
    }


def _decide(cache: dict, target: object, sid: str = "wbf-main") -> dict:
    from writ.session import gates
    return gates._can_write_check(sid, {"tool_input": {"file_path": str(target)}}, "", cache)


def _child(parent_sid: str, **overrides) -> dict:
    cache = {
        "is_subagent": True, "cache_source": "subagent_start",
        "agent_type": "writ-implementer", "role_source": "envelope",
        "role_write_scope": None, "parent_session_id": parent_sid,
    }
    cache.update(overrides)
    return cache


def _decide_as_child(parent: dict, target: object, **overrides) -> dict:
    from writ.session.cache import _write_cache
    _write_cache("wbf-parent", parent)
    return _decide(_child("wbf-parent", **overrides), target, sid="wbf-child")


def _assert_allowed(result: dict) -> None:
    assert result["can_write"] is True, result["reason"]
    assert result["reason"] is None


def _assert_refused(result: dict, tag: str, target: object = None) -> str:
    """The boundary names the path it refused, so a boundary refusal must name `target`."""
    reason = result["reason"] or ""
    assert result["can_write"] is False, "the write was allowed"
    assert reason.startswith(f"[{tag}]"), reason
    if target is not None:
        assert str(target) in reason, reason
    return reason


def _sentences(reason: str) -> list[str]:
    return re.split(r"(?<=\.)\s+", reason)


@pytest.fixture()
def place(tmp_path, monkeypatch) -> SimpleNamespace:
    """A workspace, a project in one of its worktrees, a HOME, Claude Code's temp folder,
    and an unrelated folder."""
    base = Path(os.path.realpath(str(tmp_path)))
    ws, home, elsewhere = base / "ws", base / "home", base / "elsewhere"
    claude_temp = base / "cctmp" / f"claude-{os.getuid()}"
    cache_dir = base / "session-cache"
    for d in (home / ".claude", elsewhere, claude_temp, cache_dir):
        d.mkdir(parents=True)
    root = _project(ws / ".worktrees" / "bugfix" / "proj")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WRIT_CACHE_DIR", str(cache_dir))
    monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
    return SimpleNamespace(base=base, ws=ws, root=root, home=home, elsewhere=elsewhere,
                           claude_temp=claude_temp, plans=ws / ".claude" / "plans")


# --------------------------------------------------------------------------------- #
# The workspace root.
# --------------------------------------------------------------------------------- #


class TestWorkspaceRoot:
    """Which folder counts as the workspace of a project that lives in a worktree."""

    @pytest.mark.parametrize("root, expected", [
        ("/w/.worktrees/bugfix/proj", "/w"),
        ("/w/a b/.worktrees/proj", "/w/a b"),
        ("/w/.worktrees/x/.worktrees/y", "/w"),
    ])
    def test_it_is_the_part_before_the_outermost_worktrees_folder(self, root, expected) -> None:
        assert _feature("project_boundary", "workspace_root")(root) == expected

    @pytest.mark.parametrize("root", [
        "", "/w/plain/proj", "/.worktrees/proj", "/w/.worktrees",
        "/w/.worktrees-old/proj", "/w/my.worktrees/proj",
    ])
    def test_it_is_empty_when_the_project_is_not_below_a_worktrees_folder(self, root) -> None:
        assert _feature("project_boundary", "workspace_root")(root) == ""


# --------------------------------------------------------------------------------- #
# Memory folders.
# --------------------------------------------------------------------------------- #


class TestWorkspaceMemoryFolder:
    """The workspace root's memory folder is writable from a worktree, and only that one."""

    @pytest.mark.parametrize("name", ["MEMORY.md", "facts.json", "tool.py"])
    def test_any_file_type_is_allowed_after_approval(self, place, name) -> None:
        target = _memory_dir(place.ws, place.home) / name
        _assert_allowed(_decide(_cache("approved", place.root), target))

    def test_a_markdown_file_is_allowed_before_approval(self, place) -> None:
        target = _memory_dir(place.ws, place.home) / "MEMORY.md"
        _assert_allowed(_decide(_cache("unapproved", place.root), target))

    @pytest.mark.parametrize("owner", ["root", "ws"])
    def test_an_unmatched_file_type_waits_for_the_plan_approval(self, place, owner) -> None:
        target = _memory_dir(getattr(place, owner), place.home) / "facts.json"
        _assert_refused(_decide(_cache("unapproved", place.root), target), PLAN_GATE)

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    @pytest.mark.parametrize("owner", ["root", "ws"])
    def test_a_subfolder_is_refused(self, place, owner, state) -> None:
        target = _memory_dir(getattr(place, owner), place.home) / "nested" / "MEMORY.md"
        _assert_refused(_decide(_cache(state, place.root), target), BOUNDARY, target)

    def test_another_projects_memory_folder_is_refused(self, place) -> None:
        target = _memory_dir(place.elsewhere, place.home) / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    def test_the_parent_folders_memory_is_refused_when_the_project_is_not_in_a_worktree(
        self, place
    ) -> None:
        root = _project(place.ws / "plain")
        target = _memory_dir(place.ws, place.home) / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", root), target), BOUNDARY, target)

    @pytest.mark.parametrize("home", ["unset", "elsewhere"])
    @pytest.mark.parametrize("owner", ["root", "ws"])
    def test_it_is_refused_when_home_does_not_name_it(
        self, place, monkeypatch, owner, home
    ) -> None:
        # The user database still names the folder's HOME, so reading it there would allow.
        target = _memory_dir(getattr(place, owner), place.home) / "MEMORY.md"
        monkeypatch.setattr(pwd, "getpwuid",
                            lambda uid: SimpleNamespace(pw_dir=str(place.home)))
        if home == "unset":
            monkeypatch.delenv("HOME")
        else:
            monkeypatch.setenv("HOME", str(place.elsewhere))
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)


class TestMemoryFolderNames:
    """The folder name is the one Claude Code really uses, and long names are unsupported."""

    @pytest.fixture()
    def spaced_root(self, place) -> Path:
        return _project(place.base / "No Signboard" / "my_repo")

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    def test_a_path_with_a_space_and_an_underscore_uses_the_dashed_name(
        self, place, spaced_root, state
    ) -> None:
        name = _dashed(spaced_root)
        assert name.endswith("-No-Signboard-my-repo")
        target = place.home / ".claude" / "projects" / name / "memory" / "MEMORY.md"
        _assert_allowed(_decide(_cache(state, spaced_root), target))

    def test_the_name_that_keeps_the_space_and_underscore_is_refused(
        self, place, spaced_root
    ) -> None:
        name = re.sub(r"[/.]", "-", str(spaced_root))
        assert name.endswith("-No Signboard-my_repo")
        target = place.home / ".claude" / "projects" / name / "memory" / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", spaced_root), target), BOUNDARY, target)

    def _root_of_length(self, place, length: int) -> Path:
        # One character of path gives one character of name, so the path length is the
        # name length under either encoding.
        padding = length - len(str(place.base)) - 1
        assert 0 < padding < 200, "tmp_path is too long to build a root of this length"
        root = _project(place.base / ("r" * padding))
        assert len(os.path.realpath(str(root))) == length
        return root

    def test_a_name_of_201_characters_gets_no_exemption(self, place) -> None:
        root = self._root_of_length(place, 201)
        target = _memory_dir(root, place.home) / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", root), target), BOUNDARY, target)

    def test_a_name_of_200_characters_keeps_the_exemption(self, place) -> None:
        root = self._root_of_length(place, 200)
        target = _memory_dir(root, place.home) / "MEMORY.md"
        _assert_allowed(_decide(_cache("approved", root), target))


class TestMemoryFolderSymlinks:
    """Links and `..` never carry the memory exemption to another place."""

    def test_a_linked_file_that_points_outside_is_refused(self, place) -> None:
        memory = _memory_dir(place.root, place.home)
        memory.mkdir(parents=True)
        target = memory / "MEMORY.md"
        target.symlink_to(place.elsewhere / "MEMORY.md")
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("through_link", [False, True], ids=["plain", "through a link"])
    def test_a_dot_dot_spelling_out_of_the_folder_is_refused(self, place, through_link) -> None:
        # Through the link, collapsing `..` as text would land back inside the folder.
        memory = _memory_dir(place.root, place.home)
        memory.mkdir(parents=True)
        (place.elsewhere / "deep").mkdir()
        (memory / "link").symlink_to(place.elsewhere / "deep")
        middle = ["link", ".."] if through_link else [".."]
        target = os.path.join(str(memory), *middle, "MEMORY.md")
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    def _link_one_level(self, place, owner: Path, level: str) -> Path:
        """`owner`'s memory folder with one folder on the way being a link elsewhere."""
        memory = _memory_dir(owner, place.home)
        link = {"memory": memory, "encoded": memory.parent,
                "projects": memory.parent.parent}[level]
        link.parent.mkdir(parents=True, exist_ok=True)
        real = place.elsewhere / "linked"
        real.mkdir()
        link.symlink_to(real)
        memory.mkdir(parents=True, exist_ok=True)
        assert not os.path.realpath(str(memory)).startswith(str(place.home))
        return memory

    @pytest.mark.parametrize("level", ["memory", "encoded", "projects"])
    def test_a_project_memory_folder_that_is_linked_elsewhere_gives_no_exemption(
        self, place, level
    ) -> None:
        target = self._link_one_level(place, place.root, level) / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("level", ["memory", "encoded", "projects"])
    def test_a_workspace_memory_folder_that_is_linked_elsewhere_gives_no_exemption(
        self, place, level
    ) -> None:
        target = self._link_one_level(place, place.ws, level) / "MEMORY.md"
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("owner", ["root", "ws"])
    def test_a_linked_claude_home_keeps_the_exemption(self, place, owner) -> None:
        (place.home / ".claude").rmdir()
        real = place.base / "dotfiles" / "claude"
        real.mkdir(parents=True)
        (place.home / ".claude").symlink_to(real)
        target = _memory_dir(getattr(place, owner), place.home) / "MEMORY.md"
        _assert_allowed(_decide(_cache("approved", place.root), target))


# --------------------------------------------------------------------------------- #
# Shared feature plan folders.
# --------------------------------------------------------------------------------- #


class TestSharedPlanFolder:
    """A named feature folder in the workspace's plans is writable; session folders are not."""

    @pytest.mark.parametrize("name", [
        "progress.md", "task-1/as-built.md", "task-1/data.json", "a/b/c/tool.py",
    ])
    def test_any_file_at_any_depth_is_allowed_after_approval(self, place, name) -> None:
        _assert_allowed(_decide(_cache("approved", place.root), place.plans / "feat" / name))

    @pytest.mark.parametrize("name", ["progress.md", "task-1/as-built.md"])
    def test_a_markdown_file_is_allowed_before_approval(self, place, name) -> None:
        _assert_allowed(_decide(_cache("unapproved", place.root), place.plans / "feat" / name))

    @pytest.mark.parametrize("folder", [
        "a3f9c2d47e1b80561", f"{SESSION_ID_FOLDER}-notes", f"x{SESSION_ID_FOLDER}",
    ])
    def test_a_folder_that_only_resembles_a_session_id_is_a_feature_folder(
        self, place, folder
    ) -> None:
        _assert_allowed(_decide(_cache("approved", place.root), place.plans / folder / "n.md"))

    def test_an_unmatched_file_type_waits_for_the_plan_approval(self, place) -> None:
        target = place.plans / "feat" / "data.json"
        _assert_refused(_decide(_cache("unapproved", place.root), target), PLAN_GATE)

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    def test_a_file_directly_in_plans_is_refused(self, place, state) -> None:
        target = place.plans / "stray.md"
        _assert_refused(_decide(_cache(state, place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    @pytest.mark.parametrize("folder", [SESSION_ID_FOLDER, SESSION_ID_FOLDER.upper()])
    @pytest.mark.parametrize("name", ["notes.md", "task-1/notes.md"])
    def test_a_session_folder_is_refused(self, place, state, folder, name) -> None:
        target = place.plans / folder / name
        _assert_refused(_decide(_cache(state, place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("phase", ["planning", "testing"])
    def test_plan_md_is_writable_while_planning_and_testing(self, place, phase) -> None:
        cache = _cache("unapproved", place.root)
        cache["current_phase"] = phase
        _assert_allowed(_decide(cache, place.plans / "feat" / "plan.md"))

    def test_plan_md_is_frozen_during_implementation(self, place) -> None:
        reason = _assert_refused(
            _decide(_cache("approved", place.root), place.plans / "feat" / "plan.md"), PLAN_GATE)
        assert "plan.md cannot be modified during the implementation phase" in reason

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    def test_capabilities_md_is_writable(self, place, state) -> None:
        _assert_allowed(
            _decide(_cache(state, place.root), place.plans / "feat" / "capabilities.md"))

    def test_the_parents_plans_are_refused_when_the_project_is_not_in_a_worktree(
        self, place
    ) -> None:
        root = _project(place.ws / "plain")
        target = place.plans / "feat" / "progress.md"
        _assert_refused(_decide(_cache("approved", root), target), BOUNDARY, target)


class TestSharedPlanFolderEscapes:
    """Links and `..` never carry the shared folder exemption to another place."""

    @pytest.mark.parametrize("steps", [
        ("..", "..", "..", "src", "x.py"),
        ("..", "stray.md"),
        ("..", SESSION_ID_FOLDER, "notes.md"),
    ])
    def test_a_dot_dot_spelling_out_of_a_feature_folder_is_refused(self, place, steps) -> None:
        (place.plans / "feat").mkdir(parents=True)
        target = os.path.join(str(place.plans / "feat"), *steps)
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    def test_a_link_inside_a_feature_folder_that_points_outside_is_refused(self, place) -> None:
        (place.plans / "feat").mkdir(parents=True)
        (place.plans / "feat" / "link").symlink_to(place.elsewhere)
        target = place.plans / "feat" / "link" / "x.md"
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)

    def test_a_plans_folder_that_is_a_link_gives_no_exemption(self, place) -> None:
        place.plans.parent.mkdir(parents=True)
        place.plans.symlink_to(place.elsewhere)
        target = place.plans / "feat" / "progress.md"
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)


# --------------------------------------------------------------------------------- #
# Claude Code's temp folder.
# --------------------------------------------------------------------------------- #


class TestClaudeTempZoneResolver:
    """Which recorded values count as a temp folder at write time."""

    @pytest.mark.parametrize("recorded", ["", None, "relative/claude-501"])
    def test_an_empty_missing_or_relative_value_gives_nothing(self, recorded) -> None:
        assert _feature("project_boundary", "claude_temp_zone")(recorded) == ""

    def test_a_folder_that_is_a_link_gives_nothing(self, place) -> None:
        link = place.base / "linked-temp"
        link.symlink_to(place.elsewhere)
        assert _feature("project_boundary", "claude_temp_zone")(str(link)) == ""

    @pytest.mark.parametrize("exists", [True, False])
    def test_a_value_that_is_its_own_real_path_is_returned(self, place, exists) -> None:
        folder = place.claude_temp if exists else place.base / "not-created-yet"
        assert _feature("project_boundary", "claude_temp_zone")(str(folder)) == str(folder)


class TestClaudeTempFolderWrites:
    """When the main session may write to the stamped temp folder, and when it may not."""

    @pytest.mark.parametrize("name", ["probe.py", "notes.txt", "s/1/scratchpad/data.json"])
    def test_any_file_is_allowed_before_approval_and_logged_once(self, place, name) -> None:
        target = place.claude_temp / name
        _assert_allowed(
            _decide(_cache("unapproved", place.root, claude_temp=place.claude_temp), target))
        log = Path(os.environ["WRIT_FRICTION_LOG"]).read_text().splitlines()
        rows = [r for r in map(json.loads, filter(None, log))
                if r.get("event") == "write_attempt"]
        assert [(r["file_path"], r["result"], r["gate_status"]) for r in rows] == [
            (str(target), "allow", "scratch_zone")]

    @pytest.mark.parametrize("state", ["skeletons_pending", "approved"])
    def test_it_is_allowed_in_the_later_approval_states(self, place, state) -> None:
        cache = _cache(state, place.root, claude_temp=place.claude_temp)
        _assert_allowed(_decide(cache, place.claude_temp / "probe.py"))

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    def test_the_allow_comes_from_the_temp_folder_resolver(
        self, place, monkeypatch, state, tag
    ) -> None:
        from writ.session import gates
        cache = _cache(state, place.root, claude_temp=place.claude_temp)
        target = place.claude_temp / "probe.py"
        _assert_allowed(_decide(cache, target))
        monkeypatch.setattr(gates, "claude_temp_zone", lambda recorded: "")
        _assert_refused(_decide(cache, target), tag)

    def test_a_drifted_plan_still_refuses(self, place) -> None:
        cache = _cache("drifted", place.root, claude_temp=place.claude_temp)
        _assert_refused(_decide(cache, place.claude_temp / "probe.py"), "ENF-GATE-DRIFT")

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    @pytest.mark.parametrize("name", [".env", "id_rsa"])
    def test_a_credential_name_is_refused(self, place, state, name) -> None:
        cache = _cache(state, place.root, claude_temp=place.claude_temp)
        _assert_refused(_decide(cache, place.claude_temp / name), "SEC-CREDENTIAL-WRITE")

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    def test_a_sibling_is_refused_when_the_project_is_inside_the_folder(
        self, place, state, tag
    ) -> None:
        root = _project(place.claude_temp / "proj")
        cache = _cache(state, root, claude_temp=place.claude_temp)
        _assert_refused(_decide(cache, place.claude_temp / "sibling.py"), tag)

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    @pytest.mark.parametrize("stamp", ["empty", "missing"])
    def test_without_a_stamp_the_folder_is_refused(
        self, place, monkeypatch, state, tag, stamp
    ) -> None:
        # The environment names this very folder, so resolving it at write time would allow.
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(place.claude_temp.parent))
        cache = _cache(state, place.root)
        if stamp == "missing":
            del cache["claude_temp_zone"]
        _assert_refused(_decide(cache, place.claude_temp / "probe.py"), tag)


class TestClaudeTempFolderEscapes:
    """Links and `..` never carry the temp folder exemption to another place."""

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    def test_a_dot_dot_spelling_out_of_the_folder_is_refused(self, place, state, tag) -> None:
        cache = _cache(state, place.root, claude_temp=place.claude_temp)
        target = os.path.join(str(place.claude_temp), "..", "..", "elsewhere", "x.py")
        _assert_refused(_decide(cache, target), tag)

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    def test_a_link_inside_the_folder_that_points_outside_is_refused(
        self, place, state, tag
    ) -> None:
        (place.claude_temp / "link").symlink_to(place.elsewhere)
        cache = _cache(state, place.root, claude_temp=place.claude_temp)
        _assert_refused(_decide(cache, place.claude_temp / "link" / "x.py"), tag)

    @pytest.mark.parametrize("state, tag", REFUSAL_BY_STATE)
    def test_a_stamped_folder_that_is_a_link_gives_no_exemption(self, place, state, tag) -> None:
        link = place.base / "linked-temp"
        link.symlink_to(place.elsewhere)
        cache = _cache(state, place.root, claude_temp=link)
        _assert_refused(_decide(cache, link / "x.py"), tag)


# --------------------------------------------------------------------------------- #
# Dispatched sub-agents.
# --------------------------------------------------------------------------------- #


class TestSubagentFolders:
    """A sub-agent with no declared scope gets the same folders, on its parent's approval."""

    @pytest.mark.parametrize("state, suffix", [("approved", ".json"), ("unapproved", ".md")])
    @pytest.mark.parametrize("folder", ["memory", "shared plans"])
    def test_it_may_write_the_memory_and_shared_folders(
        self, place, state, suffix, folder
    ) -> None:
        directory = (_memory_dir(place.ws, place.home) if folder == "memory"
                     else place.plans / "feat")
        _assert_allowed(_decide_as_child(_cache(state, place.root), directory / f"n{suffix}"))

    @pytest.mark.parametrize("state", ["approved", "unapproved"])
    @pytest.mark.parametrize("name", ["probe.py", "deep/data.json"])
    def test_it_may_write_any_file_in_the_parents_temp_folder(self, place, state, name) -> None:
        parent = _cache(state, place.root, claude_temp=place.claude_temp)
        _assert_allowed(_decide_as_child(parent, place.claude_temp / name))

    def test_an_unmatched_file_type_in_a_shared_folder_waits_for_the_parents_approval(
        self, place
    ) -> None:
        reason = _assert_refused(
            _decide_as_child(_cache("unapproved", place.root), place.plans / "feat" / "d.json"),
            "ENF-GATE-SUBAGENT")
        assert f"[{PLAN_GATE}]" in reason

    @pytest.mark.parametrize("state", ["approved", "unapproved"])
    @pytest.mark.parametrize("name", ["notes.md", "plan.md", "capabilities.md"])
    def test_a_session_folder_is_refused(self, place, state, name) -> None:
        target = place.plans / SESSION_ID_FOLDER / name
        _assert_refused(_decide_as_child(_cache(state, place.root), target), BOUNDARY, target)

    def test_a_temp_folder_stamped_only_in_its_own_cache_gives_no_exemption(
        self, place
    ) -> None:
        target = place.claude_temp / "probe.py"
        result = _decide_as_child(_cache("approved", place.root), target,
                                  claude_temp_zone=str(place.claude_temp))
        _assert_refused(result, BOUNDARY, target)


class TestRoleScopeStillWins:
    """A role that declares a write scope is judged by it, in these folders too."""

    @pytest.mark.parametrize("scope", [["*/tests/*"], []])
    @pytest.mark.parametrize("folder", ["temp", "memory", "shared plans"])
    def test_a_scoped_role_is_refused_in_every_exempt_folder(self, place, folder, scope) -> None:
        directory = {"temp": place.claude_temp,
                     "memory": _memory_dir(place.ws, place.home),
                     "shared plans": place.plans / "feat"}[folder]
        parent = _cache("approved", place.root, claude_temp=place.claude_temp)
        result = _decide_as_child(parent, directory / "notes.md",
                                  agent_type="writ-test-writer", role_write_scope=scope)
        _assert_refused(result, "ENF-ROLE-SCOPE")


# --------------------------------------------------------------------------------- #
# What stays refused.
# --------------------------------------------------------------------------------- #


class TestOtherOutOfProjectWritesStayRefused:
    """The three folders are the whole list: their neighbours are still out of bounds."""

    @pytest.mark.parametrize("state", ["unapproved", "approved"])
    @pytest.mark.parametrize("name", [
        "CLAUDE.md", "skills/x/SKILL.md", "mods/x.md", "memory/GLOBAL.md",
    ])
    def test_the_rest_of_the_claude_home_is_refused(self, place, state, name) -> None:
        target = place.home / ".claude" / name
        _assert_refused(_decide(_cache(state, place.root), target), BOUNDARY, target)

    @pytest.mark.parametrize("name", [
        "src/app.py", "README.md", ".claude/handoffs/s.md", ".claude/docs/01.md",
        ".worktrees/bugfix/other/src/app.py", ".worktrees/bugfix/other/.claude/plans/f/n.md",
    ])
    def test_the_rest_of_the_workspace_is_refused(self, place, name) -> None:
        target = place.ws / name
        _assert_refused(_decide(_cache("approved", place.root), target), BOUNDARY, target)


# --------------------------------------------------------------------------------- #
# The refusal text.
# --------------------------------------------------------------------------------- #


class TestRefusalSentences:
    """What a boundary refusal says about the temp folders is true for that session."""

    def _reason(self, place, **stamps) -> str:
        target = place.elsewhere / "x.py"
        return _assert_refused(
            _decide(_cache("approved", place.root, **stamps), target), BOUNDARY, target)

    @pytest.fixture()
    def os_zone(self, place) -> Path:
        zone = place.base / "osscratch"
        zone.mkdir()
        return zone

    def test_two_valid_stamps_are_both_offered_and_no_repair_is_named(
        self, place, os_zone
    ) -> None:
        reason = self._reason(place, os_zone=os_zone, claude_temp=place.claude_temp)
        offered = " ".join(s for s in _sentences(reason) if NO_DECLARATION in s)
        assert "OS temporary directory" in offered
        assert str(place.claude_temp) in offered, reason
        assert "mode set" not in reason

    def test_a_missing_temp_stamp_names_the_repair_for_that_folder(self, place, os_zone) -> None:
        reason = self._reason(place, os_zone=os_zone)
        offered = " ".join(s for s in _sentences(reason) if NO_DECLARATION in s)
        assert "OS temporary directory" in offered
        assert "mode set work" in reason, reason
        assert "re-stamp" in reason
        assert "claude code" in reason.lower()

    def test_a_missing_os_stamp_offers_only_the_claude_temp_folder(self, place) -> None:
        reason = self._reason(place, claude_temp=place.claude_temp)
        offered = " ".join(s for s in _sentences(reason) if NO_DECLARATION in s)
        assert str(place.claude_temp) in offered, reason
        assert "OS temporary directory" not in offered
        assert "mode set work" in reason

    def test_no_stamp_at_all_names_the_repair_and_offers_nothing(self, place) -> None:
        reason = self._reason(place)
        assert "mode set work" in reason
        assert "re-stamp" in reason
        assert NO_DECLARATION not in reason

    def test_a_linked_temp_folder_is_called_a_link_and_no_repair_is_named(
        self, place, os_zone
    ) -> None:
        link, real = place.base / "linked-temp", place.base / "link-target"
        real.mkdir()
        link.symlink_to(real)
        reason = self._reason(place, os_zone=os_zone, claude_temp=link)
        assert "symbolic link" in reason, reason
        assert str(real) in reason
        assert "mode set" not in reason

    def test_an_os_temp_directory_holding_the_project_is_not_offered(self, place) -> None:
        reason = self._reason(place, os_zone=place.ws, claude_temp=place.claude_temp)
        assert not [s for s in _sentences(reason)
                    if NO_DECLARATION in s and "OS temporary directory" in s], reason
        assert "mode set" not in reason

    def test_a_claude_temp_folder_holding_the_project_is_not_offered(
        self, place, os_zone
    ) -> None:
        reason = self._reason(place, os_zone=os_zone, claude_temp=place.ws)
        # The project path in the refusal starts with this folder, so only the offer counts.
        assert not [s for s in _sentences(reason)
                    if NO_DECLARATION in s and str(place.ws) in s], reason
        assert "mode set" not in reason

    @pytest.mark.parametrize("missing", ["both stamps", "the temp stamp"])
    def test_a_subagent_is_told_the_main_session_runs_the_repair(
        self, place, os_zone, missing
    ) -> None:
        parent = _cache("approved", place.root,
                        os_zone="" if missing == "both stamps" else os_zone)
        target = place.elsewhere / "x.py"
        reason = _assert_refused(_decide_as_child(parent, target), BOUNDARY, target)
        assert "main session" in reason, reason
        assert "mode set work" in reason
        assert re.search(r"(?i)\b(do not|don't|must not|never)\b[^.]*\bmode set\b", reason), (
            f"the sub-agent is not told to leave `mode set` alone: {reason}")


# --------------------------------------------------------------------------------- #
# Recording the temp folder.
# --------------------------------------------------------------------------------- #


class TestClaudeTempStamp:
    """The value recorded when a mode is set is the folder Claude Code really uses."""

    @pytest.fixture()
    def folder_name(self) -> str:
        return f"claude-{os.getuid()}"

    @pytest.fixture()
    def os_temp(self, place, monkeypatch) -> Path:
        """An OS temp directory of its own, so no expected value can match by accident."""
        zone = place.base / "ostmp"
        zone.mkdir()
        monkeypatch.setenv("TMPDIR", str(zone))
        monkeypatch.setattr(tempfile, "tempdir", str(zone))
        return zone

    @pytest.mark.parametrize("platform", ["darwin", "linux"])
    @pytest.mark.parametrize("linked", [False, True])
    def test_an_override_wins_on_any_platform(
        self, place, os_temp, monkeypatch, folder_name, platform, linked
    ) -> None:
        stamp = _feature("mode_engine", "claude_temp_stamp")
        override = place.elsewhere
        if linked:
            override = place.base / "override-link"
            override.symlink_to(place.elsewhere)
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(override))
        assert stamp() == str(place.elsewhere / folder_name)

    def test_the_mac_default_is_under_tmp_whatever_tmpdir_is(
        self, os_temp, monkeypatch, folder_name
    ) -> None:
        stamp = _feature("mode_engine", "claude_temp_stamp")
        monkeypatch.setattr(sys, "platform", "darwin")
        assert stamp() == os.path.join(os.path.realpath("/tmp"), folder_name)

    def test_the_linux_default_is_under_the_resolved_os_temp_directory(
        self, place, os_temp, monkeypatch, folder_name
    ) -> None:
        stamp = _feature("mode_engine", "claude_temp_stamp")
        link = place.base / "ostmp-link"
        link.symlink_to(os_temp)
        monkeypatch.setattr(tempfile, "tempdir", str(link))
        monkeypatch.setattr(sys, "platform", "linux")
        assert stamp() == str(os_temp / folder_name)

    def test_a_relative_override_records_nothing(self, os_temp, monkeypatch) -> None:
        stamp = _feature("mode_engine", "claude_temp_stamp")
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", "relative/tmp")
        assert stamp() == ""

    def test_a_system_without_user_ids_records_nothing(
        self, place, os_temp, monkeypatch
    ) -> None:
        stamp = _feature("mode_engine", "claude_temp_stamp")
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(place.elsewhere))
        monkeypatch.delattr(os, "getuid")
        assert stamp() == ""

    def test_setting_a_mode_records_it_and_setting_it_again_replaces_it(
        self, place, os_temp, monkeypatch, folder_name
    ) -> None:
        from writ.session.mode_engine import _apply_mode_set
        monkeypatch.chdir(place.root)
        cache: dict = {}
        for override in (place.elsewhere, place.claude_temp.parent):
            monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(override))
            _apply_mode_set(cache, "work", mode_source="explicit")
            assert cache.get("claude_temp_zone") == str(override / folder_name)
        assert cache["project_root"] == str(place.root)
        assert cache["scratch_zone"] == str(os_temp)


class TestCacheCarriesTheClaudeTempZone:
    """The recorded field exists in every cache, and only the main session's holds a value."""

    def test_a_new_cache_holds_an_empty_value(self) -> None:
        from writ.session.cache import _default_cache
        assert _default_cache().get("claude_temp_zone") == ""

    def test_an_old_cache_file_reads_back_with_an_empty_value(self, place) -> None:
        from writ.session.cache import _cache_path, _read_cache
        Path(_cache_path("wbf-old")).write_text(json.dumps({"mode": "work"}))
        cache = _read_cache("wbf-old")
        assert cache["mode"] == "work"
        assert cache.get("claude_temp_zone") == ""

    def test_a_dispatched_child_does_not_inherit_the_parents_value(self, place) -> None:
        from writ.session.cache import _read_cache, _write_cache
        from writ.session.subagent_seed import seed_subagent_cache
        _write_cache("wbf-parent",
                     _cache("approved", place.root, claude_temp=place.claude_temp))
        assert seed_subagent_cache(
            "wbf-child", "wbf-parent", cache_source="subagent_start",
            role="writ-implementer", role_source="envelope", declared_scope=None)
        child = _read_cache("wbf-child")
        assert child["parent_session_id"] == "wbf-parent"
        assert child.get("claude_temp_zone") == ""
