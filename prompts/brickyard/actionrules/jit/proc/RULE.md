---
order: 20
brief: you start a background process
stale_if: `ab proc` is removed, or the daemon finds and reaps a worker's background processes by itself so nobody registers them
watch: [brickyard:src/brickyard/procs.py#add_proc, brickyard:src/brickyard/cli.py#_proc, brickyard:src/brickyard/daemon/procwatch.py]
class: interface
when: After the worker starts a background process (runtime hook).
head: You just started a background process
trigger:
  - PostToolUse Bash,PowerShell input run_in_background
  - PostToolUse Bash,PowerShell command (?i)\bnohup\b|\bStart-Process\b|\bStart-Job\b|(?<![&|>])&\s*$
---
A background process you start: `ab proc add --pid <pid> --label "…" --cmd "…"` at once (`--keep` if it should outlive you), `ab proc rm --pid <pid>` once stopped.
