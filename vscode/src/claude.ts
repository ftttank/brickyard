// Opening conversations in the Claude Code extension (anthropic.claude-code). It has no API for other
// extensions; what it does offer: the command `claude-vscode.editor.open(sessionId?, initialPrompt?)` and the
// URI `<scheme>://anthropic.claude-code/open?session=<id>&prompt=<text>`. A prompt only fills the input box: the
// user sends it, so nothing here can drive a turn by itself.
import * as vscode from 'vscode';

const EXT = 'anthropic.claude-code';
const OPEN = 'claude-vscode.editor.open';

export function installed(): boolean {
  return !!vscode.extensions.getExtension(EXT);
}

/** The installed Claude Code extension's folder (it bundles the CLI), if any. */
export function extensionPath(): string | undefined {
  return vscode.extensions.getExtension(EXT)?.extensionPath;
}

async function hasCommand(id: string): Promise<boolean> {
  return (await vscode.commands.getCommands(true)).includes(id);
}

/** A Claude Code tab for an existing conversation, or a new one with `prompt` in its input box. */
export async function openTab(sessionId?: string, prompt?: string): Promise<void> {
  const ext = vscode.extensions.getExtension(EXT);
  if (ext && !ext.isActive) await ext.activate();
  if (await hasCommand(OPEN)) {
    await vscode.commands.executeCommand(OPEN, sessionId, prompt);
    return;
  }
  const q = new URLSearchParams();
  if (sessionId) q.set('session', sessionId);
  if (prompt) q.set('prompt', prompt);
  await vscode.env.openExternal(vscode.Uri.parse(`${vscode.env.uriScheme}://${EXT}/open?${q.toString()}`));
}

/** `<claude CLI> --resume <id>` in a terminal at the instance's own folder (a worktree the Claude Code tab can't
 * see), started directly rather than typed into a shell. `env`: the instance's board identity. */
export function openTerminal(exe: string, workdir: string, sessionId: string, name: string, env?: Record<string, string>): void {
  const term = vscode.window.createTerminal({ name: `Claude · ${name}`, shellPath: exe, shellArgs: ['--resume', sessionId],
                                              cwd: workdir, env });
  term.show();
}

/** `codex resume <thread id>` in a terminal at the instance's folder (the Codex TUI continues the conversation). */
export function openCodexTerminal(exe: string, workdir: string, threadId: string, name: string, env?: Record<string, string>): void {
  const term = vscode.window.createTerminal({ name: `Codex · ${name}`, shellPath: exe, shellArgs: ['resume', threadId], cwd: workdir, env });
  term.show();
}

/** Run a CLI in its own terminal (e.g. `codex login`), without going through a shell. */
export function runInTerminal(exe: string, args: string[], name: string): void {
  const term = vscode.window.createTerminal({ name, shellPath: exe, shellArgs: args });
  term.show();
}
