'use strict';
// Writes icons/icon.png (512x512): a brick wall on a dark tile, drawn here so the shell needs no image tool and
// carries no other project's artwork. electron-builder turns it into .ico (Windows) and .icns (macOS).
// Run: node build/make-icon.js
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const N = 512;
const BG = [38, 42, 51];
const BRICK = [196, 86, 58];
const px = Buffer.alloc(N * N * 4);

function set(x, y, [r, g, b], a = 255) {
  const i = (y * N + x) * 4;
  px[i] = r; px[i + 1] = g; px[i + 2] = b; px[i + 3] = a;
}

const R = 96;            // corner radius of the tile
const M = 64;            // margin of the wall inside the tile
const ROWS = 6, BW = 128, GAP = 10;
const BH = (N - 2 * M) / ROWS;
for (let y = 0; y < N; y++) {
  for (let x = 0; x < N; x++) {
    const cx = Math.max(R - x, 0, x - (N - 1 - R));
    const cy = Math.max(R - y, 0, y - (N - 1 - R));
    if (cx * cx + cy * cy > R * R) { set(x, y, [0, 0, 0], 0); continue; }
    let c = BG;
    if (x >= M && x < N - M && y >= M && y < N - M) {
      const row = Math.floor((y - M) / BH);
      const shift = row % 2 ? BW / 2 : 0;
      const inRow = (y - M) - row * BH;
      const inBrick = ((x - M + shift) % BW + BW) % BW;
      if (inRow >= GAP / 2 && inRow < BH - GAP / 2 && inBrick >= GAP / 2 && inBrick < BW - GAP / 2) c = BRICK;
    }
    set(x, y, c);
  }
}

function crc32(buf) {
  let c, crc = 0xffffffff;
  for (let n = 0; n < buf.length; n++) {
    c = (crc ^ buf[n]) & 0xff;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crc = (crc >>> 8) ^ c;
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type), data]);
  const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}

const raw = Buffer.alloc(N * (N * 4 + 1));
for (let y = 0; y < N; y++) px.copy(raw, y * (N * 4 + 1) + 1, y * N * 4, (y + 1) * N * 4);
const ihdr = Buffer.alloc(13);
ihdr.writeUInt32BE(N, 0); ihdr.writeUInt32BE(N, 4);
ihdr[8] = 8; ihdr[9] = 6;   // 8-bit RGBA
const png = Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr),
  chunk('IDAT', zlib.deflateSync(raw, { level: 9 })), chunk('IEND', Buffer.alloc(0))]);
const out = path.join(__dirname, '..', 'icons', 'icon.png');
fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, png);
console.log(`wrote ${out} (${png.length} bytes)`);
