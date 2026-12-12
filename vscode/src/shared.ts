// A shared board (one someone else hosts, which this family joined) in a VS Code tab (no vscode import; tested
// under node). A server on 127.0.0.1 passes every request on to the host as it comes, so the tab's page has an
// address of its own (its storage, as drafts, belongs to it) and works through asExternalUri in a remote window.
// The page is the host's own console page, opened with embed=vscode like the local console's tab (page.ts): it
// draws its own dialogs and posts links and copies to the extension. It learns of changes from the host's
// /api/events stream (R14211), passed on here without a timeout; nothing here reads the board on its own.
// The page sends the member token itself (Authorization: Bearer, read from the link's #token=...); this server
// neither reads nor keeps it.
import * as fs from 'fs';
import * as http from 'http';
import * as https from 'https';
import * as path from 'path';

export interface Joined {
  url: string;      // the host's address
  token: string;    // this member's token
  family?: string;  // the board's family name on the host
}

/** The board a family folder joined (`_runtime/coordinator.json`, written by brickyard.members), else undefined. */
export function joinedBoard(familyDir: string): Joined | undefined {
  try {
    const c = JSON.parse(fs.readFileSync(path.join(familyDir, '_runtime', 'coordinator.json'), 'utf-8'));
    if (c?.joining?.state !== 'joined' || typeof c.url !== 'string' || typeof c.token !== 'string' || !c.token) return undefined;
    return { url: c.url.replace(/\/+$/, ''), token: c.token, family: typeof c.joining.family === 'string' ? c.joining.family : undefined };
  } catch {
    return undefined;
  }
}

/** Is `link` the joined board's own link (the host's origin, with #token=...)? */
export function isBoardLink(link: string, board: Joined | undefined): boolean {
  if (!board) return false;
  try {
    const u = new URL(link);
    return u.origin === new URL(board.url).origin && /^#(.*&)?token=/.test(u.hash);
  } catch {
    return false;
  }
}

/** The board's link on the host itself (members.join_link), for a browser. */
export function hostLink(board: Joined): string {
  return `${board.url}/${board.family ? `?family=${encodeURIComponent(board.family)}` : ''}#token=${encodeURIComponent(board.token)}`;
}

// not passed on: hop-by-hop headers, and the browser's origin / referer (they name this local server, not the host)
const DROP = new Set(['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'upgrade', 'te', 'trailer',
  'host', 'origin', 'referer']);

export function passHeaders(h: http.IncomingHttpHeaders): http.OutgoingHttpHeaders {
  const out: http.OutgoingHttpHeaders = {};
  for (const [k, v] of Object.entries(h)) if (v !== undefined && !DROP.has(k.toLowerCase())) out[k] = v;
  return out;
}

/** The change stream (R14211): quiet while the board is, so it is never cut for being idle. */
export const STREAM_PATH = '/api/events';

export interface BoardOptions {
  timeoutMs?: number;
  /** The port to listen on when it is free (the page's own storage, as drafts, belongs to its address). */
  port?: number;
}

export class SharedBoardServer {
  private server?: http.Server;
  port = 0;

  /** `target`: the host's address. */
  constructor(readonly target: string, readonly opts: BoardOptions = {}) {}

  async start(): Promise<number> {
    if (this.server) return this.port;
    const want = this.opts.port;
    let s: http.Server | undefined;
    if (want && want > 0 && want < 65536) s = await this.listen(want).catch(() => undefined);
    s ??= await this.listen(0);
    this.server = s;
    this.port = (s.address() as { port: number }).port;
    return this.port;
  }

  private listen(port: number): Promise<http.Server> {
    const s = http.createServer((req, res) => this.handle(req, res));
    return new Promise((resolve, reject) => {
      s.once('error', reject);
      s.listen(port, '127.0.0.1', () => resolve(s));
    });
  }

  /** The page's address here: embed=vscode (the page's own dialogs), the board's family, and the token in the
   * #fragment (never sent). */
  pageUrl(board: Joined): string {
    const q = new URLSearchParams({ embed: 'vscode' });
    if (board.family) q.set('family', board.family);
    return `http://127.0.0.1:${this.port}/?${q.toString()}#token=${encodeURIComponent(board.token)}`;
  }

  close() {
    this.server?.closeAllConnections?.();
    this.server?.close();
    this.server = undefined;
  }

  private handle(req: http.IncomingMessage, res: http.ServerResponse) {
    // DNS-rebinding guard, as the console's own: only requests addressed to this server
    const host = (req.headers.host ?? '').toLowerCase();
    if (host !== `127.0.0.1:${this.port}` && host !== `localhost:${this.port}`) {
      res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' });
      return void res.end('forbidden');
    }
    this.forward(req, res);
  }

  private fail(res: http.ServerResponse, msg: string) {
    if (res.headersSent) return void res.destroy();
    res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify({ error: `cannot reach ${new URL(this.target).origin}: ${msg}` }));
  }

  /** Every request: passed on as it comes, the answer piped back. */
  private forward(req: http.IncomingMessage, res: http.ServerResponse) {
    const t = new URL(this.target);
    const mod = t.protocol === 'https:' ? https : http;
    const stream = new URL(req.url ?? '/', 'http://local').pathname === STREAM_PATH;
    const up = mod.request({
      protocol: t.protocol, hostname: t.hostname, port: t.port || undefined, method: req.method, path: req.url,
      headers: { ...passHeaders(req.headers), host: t.host }, timeout: stream ? 0 : this.opts.timeoutMs ?? 60000,
    }, (r) => {
      res.writeHead(r.statusCode ?? 502, passHeaders(r.headers));
      if (stream) res.flushHeaders();
      r.pipe(res);
    });
    res.once('close', () => { if (!res.writableEnded) up.destroy(); });
    up.on('timeout', () => up.destroy(new Error('no answer in time')));
    up.on('error', (e) => this.fail(res, e.message));
    req.pipe(up);
  }
}
