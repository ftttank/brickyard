// The console tab's webview page (no vscode import; tested under node). The console runs in an iframe there.
// VS Code sandboxes webviews without allow-modals / allow-popups, so the console, opened with ?embed=vscode,
// draws its own dialogs and posts links (and copies) to this page, which hands them to the extension. The
// extension's word that the page language changed goes the other way, into the frame.
import { randomBytes } from 'crypto';

/** Messages the console may post: open a link outside VS Code, or put text on the clipboard. */
export const MESSAGE_TYPES = ['brickyard.open', 'brickyard.copy'];

/** Only http(s) links leave the webview. */
export function isWebUrl(u: unknown): u is string {
  if (typeof u !== 'string') return false;
  try {
    return ['http:', 'https:'].includes(new URL(u).protocol);
  } catch {
    return false;
  }
}

/** `src`: the page in the frame; `origin`: its origin, the only one whose messages count. */
export function consoleHtml(src: string, origin: string, nonce = randomBytes(16).toString('base64')): string {
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  return `<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src ${esc(origin)}; style-src 'unsafe-inline'; script-src 'nonce-${nonce}';">
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden}iframe{border:0;width:100%;height:100%;display:block}</style>
</head><body><iframe src="${esc(src)}" title="Brickyard console" allow="clipboard-read; clipboard-write"></iframe>
<script nonce="${nonce}">
const vscode = acquireVsCodeApi();
const frame = document.querySelector('iframe');
const TYPES = ${JSON.stringify(MESSAGE_TYPES)};
const ORIGIN = ${JSON.stringify(origin).replace(/</g, '\\u003c')};
// the tab's visibility, from the extension and from this document: the console pauses its refresh while hidden
let hostVisible = true;
function setVisibility() {
  frame.contentWindow.postMessage({ type: 'brickyard.visibility', visible: hostVisible && !document.hidden }, ORIGIN);
}
frame.addEventListener('load', setVisibility);
document.addEventListener('visibilitychange', setVisibility);
window.addEventListener('message', (e) => {
  const d = e.data;
  if (!d) return;
  if (e.source === frame.contentWindow) {
    if (e.origin === ORIGIN && TYPES.includes(d.type)) vscode.postMessage({ type: d.type, url: String(d.url || ''), text: String(d.text || '') });
  } else if (d.type === 'brickyard.visibility') {
    hostVisible = d.visible === true;
    setVisibility();
  } else if (d.type === 'brickyard.lang') {
    // from the extension: the other tab's 中/EN button (i18n.ts)
    frame.contentWindow.postMessage({ type: 'brickyard.lang', lang: String(d.lang) }, ORIGIN);
  }
});
</script></body></html>`;
}
