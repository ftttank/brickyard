// HTTP client for the console API (brickyard/ui/server.py): GET /api/*, POST with `X-AB-UI: 1`.
// Node sets Host to 127.0.0.1:<port>, which passes the server's loopback check.
import * as http from 'http';

export class ConsoleError extends Error {
  constructor(message: string, readonly status?: number) {
    super(message);
  }
}

export class ConsoleClient {
  /** base = http://127.0.0.1:<port>/ ; family = the name passed as ?family= (the console's home when empty) */
  constructor(readonly base: string, readonly family?: string) {}

  url(p: string, query: Record<string, string> = {}): string {
    const u = new URL(p.replace(/^\//, ''), this.base);
    if (this.family) u.searchParams.set('family', this.family);
    for (const [k, v] of Object.entries(query)) u.searchParams.set(k, v);
    return u.toString();
  }

  get(p: string, query: Record<string, string> = {}, timeoutMs = 15000): Promise<any> {
    return this.request('GET', this.url(p, query), undefined, timeoutMs);
  }

  post(p: string, body: Record<string, unknown>, timeoutMs = 30000): Promise<any> {
    return this.request('POST', this.url(p), body, timeoutMs);
  }

  /** true when something answers on the port (the static page; cheap, unlike /api/state). */
  async ping(timeoutMs = 2000): Promise<boolean> {
    try {
      await this.request('GET', new URL('/app.css', this.base).toString(), undefined, timeoutMs, false);
      return true;
    } catch {
      return false;
    }
  }

  /** R14225: hold GET /api/events open (ui/push.py) and hand each `data:` line to `onMsg` as an object; `onEnd`
   * once, when the stream ends or cannot open (with why). No deadline: the stream is quiet while the board is.
   * -> a function that closes it (onEnd is then not called). */
  listen(onMsg: (m: any) => void, onEnd: (why: string) => void): () => void {
    let over = false;
    const end = (why: string) => {
      if (over) return;
      over = true;
      onEnd(why);
    };
    const req = http.request(this.url('/api/events'), { method: 'GET', headers: { Accept: 'text/event-stream' } }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        return end(`HTTP ${res.statusCode}`);
      }
      let buf = '';
      res.setEncoding('utf-8');
      res.on('data', (d: string) => {
        buf += d;
        for (let i = buf.indexOf('\n'); i >= 0; i = buf.indexOf('\n')) {
          const line = buf.slice(0, i).trim();
          buf = buf.slice(i + 1);
          if (!line.startsWith('data:')) continue;
          try {
            const m = JSON.parse(line.slice(5));
            if (m && typeof m === 'object') onMsg(m);
          } catch {
            /* not a message */
          }
        }
      });
      res.on('end', () => end('ended'));
      res.on('close', () => end('closed'));
      res.on('error', (e) => end(String(e.message)));
    });
    req.on('error', (e) => end(String(e.message)));
    req.end();
    return () => {
      over = true;
      req.destroy();
    };
  }

  /** Settles exactly once: on the whole reply, an error, a connection closed before the reply ended, or the
   * deadline (`timeoutMs` for the whole exchange, so a reply cut off mid-body cannot hang the side bar). */
  private request(method: string, url: string, body: unknown, timeoutMs: number, json = true): Promise<any> {
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer: NodeJS.Timeout | undefined;
      const finish = (fn: () => void) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        fn();
      };
      const fail = (e: unknown) => finish(() => reject(e instanceof ConsoleError ? e : new ConsoleError(String((e as any)?.message ?? e))));
      const data = body === undefined ? undefined : Buffer.from(JSON.stringify(body), 'utf-8');
      const headers: Record<string, string | number> = { Accept: 'application/json' };
      if (method === 'POST') {
        headers['X-AB-UI'] = '1';
        headers['Content-Type'] = 'application/json';
        headers['Content-Length'] = data ? data.length : 0;
      }
      const req = http.request(url, { method, headers }, (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (c: Buffer) => chunks.push(c));
        res.on('error', fail);
        res.on('aborted', () => fail(new ConsoleError('connection closed')));
        res.on('close', () => {
          if (!res.complete) fail(new ConsoleError('connection closed'));
        });
        res.on('end', () => {
          if (!res.complete) return fail(new ConsoleError('connection closed'));
          finish(() => {
            const text = Buffer.concat(chunks).toString('utf-8');
            if (!json) {
              return (res.statusCode ?? 500) < 400 ? resolve(text) : reject(new ConsoleError(text, res.statusCode));
            }
            let parsed: any = null;
            try {
              parsed = text ? JSON.parse(text) : null;
            } catch {
              /* not JSON */
            }
            if ((res.statusCode ?? 500) >= 400) {
              reject(new ConsoleError(parsed?.error ?? text ?? `HTTP ${res.statusCode}`, res.statusCode));
            } else {
              resolve(parsed);
            }
          });
        });
      });
      timer = setTimeout(() => {
        fail(new ConsoleError('timed out'));
        req.destroy();
      }, timeoutMs);
      req.on('error', fail);
      if (data) req.write(data);
      req.end();
    });
  }
}
