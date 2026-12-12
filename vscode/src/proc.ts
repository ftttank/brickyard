// Running a CLI (Codex) for a command. No vscode import (tested under node).
import { execFile } from 'child_process';

/** execFile arguments for `exe args`. Node refuses to spawn a Windows .cmd / .bat (npm's codex.cmd shim)
 * without a shell, so such a file runs through cmd.exe, the line quoted the way Node's own shell option does. */
export function spawnArgs(exe: string, args: string[], win = process.platform === 'win32',
                          comspec = process.env.ComSpec || 'cmd.exe'): { file: string; args: string[]; verbatim: boolean } {
  if (!win || !/\.(cmd|bat)$/i.test(exe)) return { file: exe, args, verbatim: false };
  const q = (s: string) => (/[\s"&|<>^()%!,;=]/.test(s) || !s ? `"${s.replace(/"/g, '""')}"` : s);
  return { file: comspec, args: ['/d', '/s', '/c', `"${[`"${exe}"`, ...args.map(q)].join(' ')}"`], verbatim: true };
}

export interface RunResult {
  /** exit code; null when it was killed (timeout) */
  code: number | null;
  stdout: string;
  stderr: string;
  /** set when the program could not be started at all */
  error?: string;
}

export function run(exe: string, args: string[],
                    opts: { cwd?: string; timeoutMs?: number; env?: NodeJS.ProcessEnv } = {}): Promise<RunResult> {
  return new Promise((resolve) => {
    const s = spawnArgs(exe, args);
    try {
      execFile(s.file, s.args, { cwd: opts.cwd, env: opts.env, windowsHide: true, timeout: opts.timeoutMs ?? 30000,
                                 windowsVerbatimArguments: s.verbatim, encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 },
        (err, stdout, stderr) => {
          const code = (err as any)?.code;
          if (err && typeof code === 'string') {
            resolve({ code: null, stdout: stdout ?? '', stderr: stderr ?? '', error: err.message });
          } else {
            resolve({ code: err ? (typeof code === 'number' ? code : null) : 0, stdout: stdout ?? '', stderr: stderr ?? '' });
          }
        });
    } catch (e: any) {   // spawn can throw at once (EINVAL, a bad path)
      resolve({ code: null, stdout: '', stderr: '', error: String(e?.message ?? e) });
    }
  });
}
