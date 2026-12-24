# Changelog

## [1.12.0+frozenfroze.5] (this fork, on the V1 code)

### Upgrading

Restart the Writ daemon, then run `writ mode set work <session_id>` again in each open Work session. The command restarts the cycle, so the plan and test skeletons need approval again. Until then Claude Code's temp folder stays refused in that session when it lies outside the OS temp directory, as it does by default on macOS, and a boundary refusal names the command. On Linux the folder is normally inside the OS temp directory, which was already exempt, so an open session there can carry on.

### Changed

- **Work mode allows three more out-of-project folders with no `## Files` entry**, for the main session and for sub-agents whose role declares no write scope: Claude Code's temp folder (`claude-<uid>`, where the session scratchpad lives), the workspace root's memory folder, and the workspace root's shared plan folders (`.claude/plans/<feature>/`, but not a folder named like a session id). The workspace root is the folder that holds `.worktrees` when the project is a worktree below it. Before approval the temp folder takes any file and the other two take only what the exclusion list matches, such as `.md` files. Every other out-of-project write is still refused, and symbolic links and `..` do not carry the exemption elsewhere (docs/adr/ADR-project-write-boundary.md).
- **A memory folder reached through a symbolic link is no longer exempt.** A linked `~/.claude` still works; a linked `projects`, project or `memory` folder below it does not.
- **The boundary refusal says what is true of each temp folder for that session**: exempt, not recorded, a symbolic link, or not exempt because the project is inside it. A sub-agent is told that the main session runs `mode set`, instead of being handed the command.

### Fixed

- **Memory and transcript folders are found for paths with a space, an underscore or a non-ASCII letter.** Writ replaced only `/` and `.` when deriving the folder name; Claude Code replaces every character that is not an ASCII letter or digit.

## Unreleased — Writ V2 architecture rebuild

- Created a separate architecture-rebuild branch.
- Superseded the V1 documentation tree with a coherent V2 implementation specification and HTML architecture site.
- Defined the trusted execution kernel, policy authorization, human-approval binding, graph intelligence, host adapters, data ownership and verification gates.
- Left the existing V1 implementation untouched as reference material pending replacement.

> This entry describes documentation and architecture planning only. It does **not** indicate that a V2 runtime or migration has shipped. Historical V1 release notes remain available in the main branch and Git history.
