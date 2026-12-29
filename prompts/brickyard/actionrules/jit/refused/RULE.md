---
order: 30
brief: a step is refused for good
stale_if: the calls it names (push, recursive delete, worktree remove, branch -D, making or deleting a tag, home config writes) become approvable headless, or `ab publish` / `--type unblock` are removed (R1464)
watch: [brickyard:src/brickyard/publish.py, brickyard:adapters/claude_code/runtime_claude.py, brickyard:adapters/claude_code/action_rules_hook.py#home_config]
class:
  - wish: a push only for an item the user posted asking for one
  - interface: the rest (what is refused for good, the command instead)
when: Just before a call that is refused for good, such as a recursive delete or a write to the home config (runtime hook).
head: If this call is refused, it is refused for good: nobody can approve it
trigger:
  - PreToolUse Edit,Write,MultiEdit path home-config
  - PreToolUse Bash,PowerShell command (?i)(?:^|[\n;&({`!]|(?<!\\)\||\b(?:sudo|then|do|else|xargs|exec|env|time|timeout|nohup)\b[^\n;|&"']*[ \t]|\b[a-z_]\w*=[^\s;|&]*[ \t]|\b(?:ba|z|da)?sh[ \t]+-\w*c[ \t]+["']|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n;|&"']*[ \t]["']?)[ \t]*(?:[^\s;|&"']*/)?(?:rm\s+-[a-zA-Z]*[rR][a-zA-Z]*\b|Remove-Item\b[^\n;|]*-Recurse\b|git[ \t]+-C[ \t][^\n]*[ \t](?:push|worktree[ \t]+remove|branch[ \t]+-D)|git(?:\.exe)?(?:[ \t]+(?:-c|--git-dir|--work-tree|--namespace)[ \t]+(?:"[^"]*"|'[^']*'|[^\s;|&"'])+|[ \t]+-(?:"[^"]*"|'[^']*'|[^\s;|&"'])+)*[ \t]+(?:push\b|worktree[ \t]+remove\b|branch[ \t]+(?:-[^\s;|&]+[ \t]+)*-D\b|tag[ \t]+(?:-[asumfde]\w*|--(?:annotate|sign|no-sign|local-user|message|file|force|delete|edit|cleanup|trailer|create-reflog)\b|(?!\d*[<>])[^\s;|&)}#-])))
---
`git push` is refused for good; the one way up is `ab publish <repo> --item <id>`: only for an item the user posted asking for a push, only one of the family's Code repos with a cloud remote; it pushes the merged base, never forced, through the same privacy scan as the push thread (`push_guard.json`, home path, git email; `--dry-run` first shows what would go). Is the commit to push still only on your branch (not merged into the base yet)? Do not close the card saying someone will push later without naming the step: `ab done <id> --after-merge "ab publish <repo> --item <id>" --fields-file <path>`; once your branch merges, the board posts a new card under it whose worker publishes.

Making, moving or deleting a tag (`git tag <name>`, `-d`, `-f`) is refused too (listing tags is not); a version tag the user asked for on the board goes up with `ab publish <repo> --item <id> --tag vX.Y.Z` (R15903): an annotated tag on the remote branch tip, a name the remote already has is refused, no Release, no version bump. Never hand a tag to the user as an unblock card.

A step refused for good headless (`rm -rf`, `git worktree remove`, `branch -D`, home config writes, anything needing a screen or login): `ab post --to user --type unblock --parent <id> --title "<what to do>" --body-file <_scratch file>` (command, why refused, how to check).
