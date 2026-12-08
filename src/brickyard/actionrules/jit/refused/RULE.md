---
order: 30
brief: a step is refused for good
stale_if: the calls it names (push, recursive delete, worktree remove, branch -D, tag, home config writes) become approvable headless, or `ab publish` / `--type unblock` are removed (R1464)
when: Just before a call that is refused for good, such as a recursive delete or a write to the home config (runtime hook).
head: If this call is refused, it is refused for good: nobody can approve it
trigger:
  - PreToolUse Edit,Write,MultiEdit path home-config
  - PreToolUse Bash,PowerShell command (?i)\brm\s+-[a-zA-Z]*[rR][a-zA-Z]*\b|\bRemove-Item\b[^\n;|]*-Recurse\b|\bgit\b[^\n;|&]*\b(?:worktree\s+remove|branch\s+-D|tag|push)\b
---
`git push` is refused for good; the one way up is `ab publish <repo> --item <id>` (R1464): only for an item the user posted asking for a push, only one of the family's Code repos with a cloud remote; it pushes the merged base, never forced, through the same privacy scan as the push thread (`push_guard.json`, home path, git email; `--dry-run` first shows what would go). Never push on your own initiative. Is the commit to push still only on your branch (not merged into the base yet)? Do not close the card saying someone will push later without naming the step — nobody would (R6466): `ab done <id> --after-merge "ab publish <repo> --item <id>" --fields-file <path>`; the card shows as awaiting merge and, once your branch merges, the board posts a new card under it whose worker publishes (R8198).

A step refused for good headless (`rm -rf`, `git worktree remove`, `branch -D`, `git tag`, home config writes, anything needing a screen or login): `ab post --to user --type unblock --parent <id> --title "<what to do>" --body-file <_scratch file>` (command, why refused, how to check), then `ab wait <id> --on children`; do not retry it another way.
