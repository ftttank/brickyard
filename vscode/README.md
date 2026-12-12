# Brickyard for VS Code

The [brickyard](https://github.com/ftttank/brickyard) console in an editor tab, and its board in the side bar.
In brickyard, coding agents (Claude Code, Codex, DeepSeek, and ACP agents such as Gemini CLI) work on the cards of
a shared board, and a daemon starts and stops them.

- Three side bar views: Needs You (questions for you, proposals to approve, tasks without a workload, alerts),
  Tasks, and Sessions (the daemon, workloads and instances).
- The console in an editor tab, or in a browser.
- "Set Up Workspace" makes a plan and a board for a project (`ab plan init` or `ab plan adopt`).
- Start, pause and terminate a family's daemon.
- "Choose Agent Backend" switches between Claude Code, Codex, DeepSeek and ACP. It asks for a missing DeepSeek API
  key and offers the Codex sign-in.
- Open the conversation of a Claude Code or Codex instance.
- A shared board that someone else hosts, in a tab, with a model menu for new tasks.
- The pages in English or Simplified Chinese (the 中/EN button).

The extension needs a brickyard checkout (its folder goes in the setting `brickyard.repoPath`) and Python 3.11 or
newer. Setup and details are in
[docs/vscode.md](https://github.com/ftttank/brickyard/blob/HEAD/docs/vscode.md).
