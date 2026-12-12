# VS Code extension

`vscode/` holds a VS Code extension, Brickyard. It opens the console in an editor tab and lists tasks, questions
and instances in the side bar. It works through the console's HTTP API and the brickyard CLI and keeps no board
state of its own.

## Requirements

- A brickyard checkout. The console and the extension's commands run from it. Set `brickyard.repoPath` to its
  folder, or leave the setting empty when the checkout is open in the window.
- Python 3.11 or newer (`brickyard.python`, default `python`).
- Node.js 22 or newer, to build the extension.
- The Claude Code extension (`anthropic.claude-code`) is optional. Open Conversation uses it to show a Claude Code
  instance in a Claude Code tab; without it, the conversation opens in a terminal that runs the Claude Code CLI.
- For the Codex backend, the `codex` CLI (npm's `codex.cmd` works too). When it is not on PATH, the extension uses
  the CLI that comes with the Codex extension for VS Code (`openai.chatgpt`).

## Build and install

```
cd vscode
npm ci
npm test            # compiles, then runs tests/vscode/*.test.js under Node (no VS Code needed)
npm run package     # writes brickyard-vscode-<version>.vsix
code --install-extension brickyard-vscode-0.1.0.vsix
```

npm 10.9 and later check the Node version against `devEngines` in `vscode/package.json` and stop with an error on
an older Node. After pulling a newer checkout, run the same steps again.

## Set up a project

Run "Brickyard: Set Up Workspace" in the project's window and enter a family name; a new plan also asks for a
one-sentence goal. The command writes only `.planning/<family>/`:

- with no `task_plan.md` there, `ab plan init` makes a plan and an empty board;
- with a `task_plan.md` but no board, `ab plan adopt` adds the board;
- with both, it changes nothing.

The new workload is paused and no daemon starts. [plan.md](plan.md) describes what the two commands write.

## Side bar

The Brickyard icon in the activity bar has three views. They read the console's state once each time the side bar
opens, and again when you click Refresh in a view's title bar. With `brickyard.autoRefresh` on, they also reload
every `brickyard.refreshSeconds` seconds (300 or more) while the side bar is visible and the VS Code window has
focus. They do not watch the board files, and they never start a console to read it.

- Needs You: questions for you, proposals that wait for your approval, tasks without a workload, and alerts. Click
  a question to answer it. A question with options shows them as a list, and one pick answers all rows of a
  question that has several.
- Tasks: grouped into Needs you, In progress and Done. A task can be marked as read or cancelled. Tasks without a
  workload are in the Needs you group and can be routed there too; the Needs You view and the status bar count them.
- Sessions: the daemon, then each workload with its instances and their backends. An instance can be stopped or
  opened as a conversation. The view's "..." menu has Start Daemon, Pause Family, Terminate Family and Choose
  Agent Backend.

The status bar shows how many items need you.

## Console

"Brickyard: Open Console" shows the console page in a tab. When no console runs, the extension starts one with
`python -m brickyard.ui --family-dir <family> --port <port> --detach`. That process is created outside VS Code's
process tree, so it keeps running after a window reload or after VS Code exits. It writes its port to
`<family>/_runtime/console.json`, where the extension finds it. Sibling families in one `.planning` folder share
a console.

VS Code webviews do not show the browser's confirm and prompt dialogs. The console in the tab is opened with
`?embed=vscode` and draws them in the page, so Pause, Terminate, Stop, Cancel, Rewind and the family rename and
delete ask there. Its http(s) links open in the external browser (VS Code may ask whether you trust the site), and
copies go through the editor's clipboard. "Brickyard: Open Console in Browser" opens the same console in a
browser, and the refresh button in the tab's title bar (Reload Page) loads the page again.

The page reads the board when it opens and again when you click Refresh in its header. Auto off turns on a
five-minute refresh for that tab. The refresh pauses while the tab is hidden or VS Code is in the background, and
it is off again after the page reloads.

To stop the console, end its `python -m brickyard.ui` process. The board is not affected.

### Page language

The console and shared board pages have a 中/EN button at the top right. It switches the page between Chinese and
English, both tabs follow, and the choice is kept. Until it is used, the pages follow VS Code's display language.
The extension shows the page through a local server on 127.0.0.1 that adds a script to it. The script replaces
the page's buttons, headings, tooltips and status words from the dictionary `vscode/i18n/zh-cn.json`. Task titles,
task text, messages, tables and code stay as written, and text missing from the dictionary stays in English. The
page's own code still reads the English text.

`npm run i18n:missing` in `vscode/` lists the console text (`src/brickyard/ui/static/app.js` and `index.html`)
that the dictionary does not translate and `vscode/i18n/skip.json` does not mark as staying English. It always
exits 0. `npm run i18n:missing -- --skip-all` adds everything it lists to the skip list.

## Shared board

After this family joins someone else's board (Cooperate, then Join a shared board, in the console), "Brickyard:
Open Shared Board" opens that board in a tab. The console's family list also offers "<family> · shared", which
this machine's console serves with its own version of the page. The tab shows the console page bundled with the
extension (copied from `src/brickyard/ui/static` when the extension is compiled), so a host on an older version
cannot start its own refresh timers in it. A local server on 127.0.0.1 serves that page, passes the data requests
on to the host and adds two scripts to the page. The first shows the page's confirm, prompt and alert dialogs as
VS Code dialogs and hands links and copies to the extension. The second draws the model menu described below. The
member token stays in the fragment of the page's address; the page sends it to the host itself. While the tab is
hidden or VS Code is in the background, the local server refuses `/api/` reads and drops the open ones.

On a shared board, Auto off turns on a five-minute check of `GET /api/summary` (the count of items that need you
and the daemon's state) instead of the whole board. The full board loads when the tab opens, on Refresh and after
an action. If the host has no summary route, redirects, or answers with anything but a summary under 4 KiB, the
check turns itself off and does not fall back to the whole board. "Brickyard: Open Shared Board in Browser" opens
the board through this machine's console (`?family=shared:<family>`), so the token is not in the address.

A member's state carries the owner's model list (R10228), so the New task box has Model and Effort selects. In the
tab they become one menu. It lists the owner's models with the names and descriptions this machine's Claude Code
CLI gives them, with older models under "More models", and shows effort as a slider with the levels the chosen
model takes. The CLI is asked with a stream-json `initialize` request; it sends no prompt, so no tokens are spent.
Without the CLI the menu shows the model ids. The pick goes with the card as the selects' would. It applies when
the owner's daemon runs the card; a member's runner starts every card with the member's own defaults (R12888).

## Daemon

"Brickyard: Start Daemon" calls the console's Start, like the button in the page. It removes the shutdown marker,
sets paused workloads back to running (committed to `task_plan.md`), starts the daemon and registers the family's
watchdog as a Windows scheduled task. The daemon starts instances as `policy.json` allows and they spend tokens,
so the command asks first.

- When the family is neither paused nor terminated and its daemon runs, the command only says so.
- When the family is paused and its daemon still runs, it resumes the paused workloads and starts no second daemon.
- A daemon that exited without Terminate, or that only ran single `tick`s, shows as not running in Sessions. Start
  Daemon starts it and leaves paused workloads paused; the console's Start is not offered in that state.

When the start fails, the command shows the console's reason. It warns when the watchdog task was not registered.

"Brickyard: Pause Family" and "Brickyard: Terminate Family" ask first and do what the console's Pause and Terminate
do. Pause sets every workload to paused, and the daemon stops the running instances; Start Daemon resumes them.
Terminate stops the daemon and removes its watchdog task until the next Start Daemon.

## Choose an agent backend

"Brickyard: Choose Agent Backend" lists the backends under `adapters/`: Claude Code, Codex, DeepSeek and ACP. The
pick is written to this family's entry in `~/.config/brickyard/policy.json` (`families.<plan folder>.runtime`),
and new instances use it after the daemon restarts. [adapters.md](adapters.md) lists what each backend needs.
The extension checks two of them before it writes the pick:

- DeepSeek: when neither `DEEPSEEK_API_KEY` nor the key file holds a key, it asks for one and saves it to
  `~/.config/brickyard/deepseek_api_key`, where the daemon reads it. DeepSeek instances run on the Claude Code
  CLI, so they need `claude` too.
- Codex: it runs `codex login status`. When Codex is not signed in and `CODEX_API_KEY` is not set, it offers to
  run `codex login` in a terminal. When the CLI does not start, it shows why.

Both checks come from the adapter manifests (`api_key` and `login`). The ACP backend, which runs Gemini CLI by
default, has no check: install `gemini` and sign in with it once, or set `GEMINI_API_KEY`. The Gemini and Vertex
backends were removed in R12838; a family that used one needs another backend, picked with this command.

## Open an instance's conversation

Claude Code and Codex instances can be opened as interactive conversations. DeepSeek and ACP instances cannot; send
them a message with Attach in the console. A DeepSeek instance runs on the Claude Code CLI, but opened here it
would continue with your own Claude login, so the extension does not offer it. A session you run yourself gets
no Open Conversation while it is live.

The Claude Code extension has no API for other extensions. It offers the command
`claude-vscode.editor.open(sessionId, prompt)` and the URI
`vscode://anthropic.claude-code/open?session=<id>&prompt=<text>`. A prompt only fills the input box and waits for
you to send it, so the extension cannot start a turn. The daemon's turns still run headless with `claude -p`.

Open Conversation works in three steps.

1. When the instance still runs, the extension asks the daemon to stop it and waits until the registry says it
   stopped, since two processes must not drive one conversation. The daemon lets the current turn finish, and an
   instance that holds tasks writes a hand-off first. Only the daemon can stop an instance. When no daemon runs
   (terminated, exited without Terminate, never ticked, or only ran single `tick`s), the extension says so and
   offers Start Daemon, which then leaves paused workloads paused. When the wait times out or you cancel it, the
   extension shows the instance's state; run Open Conversation again once the daemon has ended it.
2. A Claude Code instance whose working folder is the workspace folder opens in a Claude Code tab. A Claude Code
   tab does not see an instance that works in its own worktree, and without the Claude Code extension there is no
   such tab. In those cases the extension opens a terminal in the instance's folder that runs the Claude Code CLI
   with `--resume <id>`. It looks for the CLI in `AB_CLAUDE_EXE`, then `claude` on PATH (for npm's `claude.cmd`, the
   `claude.exe` beside it), then the CLI of the Claude desktop app, then the CLI of the Claude Code extension. When
   it finds none, it asks you to install the CLI or to set `AB_CLAUDE_EXE`.
3. A Codex instance opens in a terminal in its working folder that runs `codex resume <thread id>`. Codex picks the
   thread id in the instance's first turn, and the extension reads it from the daemon's registry.

The terminals of steps 2 and 3 carry the instance's board identity: `AB_BOARD`, `AB_WORKLOAD`, `AB_INSTANCE` (the
board's instance id), `AB_PLAN_DIR` when the workload has a plan folder, and a `PYTHONPATH` with the checkout's
`src` first.

## Environment of background instances

A daemon started from VS Code inherits the editor's environment. Every backend removes these variables when it
starts an instance: `VSCODE_*` (the editor's IPC handles), a `GIT_ASKPASS` that points into VS Code,
`ELECTRON_RUN_AS_NODE`, `ENABLE_IDE_INTEGRATION`, and `TERM_PROGRAM=vscode` with `TERM_PROGRAM_VERSION` (a CLI
that sees them may try to connect to the editor). VS Code's git commit editor in `GIT_EDITOR` becomes `true`; a
`GIT_ASKPASS` or `GIT_EDITOR` of your own stays. Variables of an outer Claude Code or Codex session, such as
`CLAUDECODE` and `CODEX_THREAD_ID`, do not reach instances either. The handles stop working when VS Code closes,
and the daemon and its instances keep running after that. The rules are in `brickyard.runtime.editor_env`. The
extension starts its own Python processes without the `VSCODE_*`, `ELECTRON_RUN_AS_NODE` and editor
`GIT_ASKPASS` variables as well.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `brickyard.repoPath` | empty | the brickyard checkout |
| `brickyard.python` | `python` | the Python that runs brickyard |
| `brickyard.familyDir` | empty | the family folder to show (`${workspaceFolder}` works); empty: the first one in the workspace |
| `brickyard.consolePort` | 0 | the port of a console the extension starts; 0 picks a free one |
| `brickyard.autoStartConsole` | off | start the console when a workspace with a board opens |
| `brickyard.autoRefresh` | off | reload the side bar on a timer while it is visible and the window has focus |
| `brickyard.refreshSeconds` | 300 | seconds between those reloads; a smaller value counts as 300 |

## Limits

- Tested on Windows only, like brickyard itself.
- The side bar shows what the console sends. While no console runs, it shows a button that starts one.
- A conversation opened with Open Conversation runs without the hooks the daemon gives its instances. In the
  terminal it opens, `python -m brickyard inbox` shows the board's inbox. Elsewhere, name everything:
  `python -m brickyard --board <project>/.planning/<family>/_board --as <workload> --instance <id> inbox`, where
  `<id>` is the board's instance id (the first line of the instance's tooltip in Sessions), not a Codex thread
  id, and brickyard is importable (`pip install -e <checkout>`, or `PYTHONPATH=<checkout>/src`).
- The page translation replaces known texts one by one. Text missing from the dictionary stays in English.

## Uninstall

1. Stop the daemon with "Brickyard: Terminate Family" (or Terminate in the console), then end the console process.
2. Uninstall the extension. `.planning/<family>/` stays as a record.
