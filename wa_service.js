/**
 * wa_service.js — Layanan WhatsApp lokal untuk WA Checker (tanpa Z-API).
 *
 * Setiap user Telegram menautkan WhatsApp-nya sendiri lewat KODE PAIRING
 * (tanpa scan QR). Pengecekan nomor memakai WhatsApp milik user itu.
 *
 * Butuh: Node.js 20+  dan  npm install @whiskeysockets/baileys
 * Jalan di 127.0.0.1 (hanya bisa diakses dari server sendiri).
 *
 * Endpoint (JSON):
 *   GET  /health
 *   GET  /status?user=<telegram_id>      -> {status, phone}
 *   POST /pair   {user, phone}           -> {code}   (kode 8 digit, format XXXX-XXXX)
 *   POST /check  {user, phones:[...]}    -> {results:[{phone, exists}]}
 *   POST /logout {user}                  -> {ok:true}
 *
 * status: none | pairing | connecting | connected | idle | logged_out | disconnected
 * Error : {error:<kode>, message} kode = not_linked | logged_out | timeout | busy |
 *         server_busy | pair_failed | bad_request | unauthorized | not_found
 *
 * Pengaturan (.env, opsional):
 *   WA_SERVICE_PORT=3210      WA_SERVICE_SECRET=     WA_SESSION_DIR=./wa_sessions
 *   WA_IDLE_MINUTES=10        WA_MAX_ACTIVE=20       WA_PAIR_MINUTES=3
 */
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = parseInt(process.env.WA_SERVICE_PORT || '3210', 10);
const HOST = process.env.WA_SERVICE_HOST || '127.0.0.1';
const SECRET = process.env.WA_SERVICE_SECRET || '';
const SESSION_DIR = path.resolve(process.env.WA_SESSION_DIR || path.join(__dirname, 'wa_sessions'));
const IDLE_MS = parseFloat(process.env.WA_IDLE_MINUTES || '10') * 60_000;
const MAX_ACTIVE = parseInt(process.env.WA_MAX_ACTIVE || '20', 10);
const PAIR_MS = parseFloat(process.env.WA_PAIR_MINUTES || '3') * 60_000;
const CHUNK = 10;          // nomor per panggilan onWhatsApp
const CHUNK_DELAY = 1200;  // jeda antar panggilan (ms), mengurangi risiko diblokir
const MAX_PHONES = 500;

fs.mkdirSync(SESSION_DIR, { recursive: true });

// ------------------------------------------------------------------ util
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(new Date().toISOString(), '[wa]', ...a);

class WaErr extends Error {
  constructor(code, message, http = 400) { super(message); this.code = code; this.http = http; }
}

function withTimeout(promise, ms, code, message) {
  let t;
  return Promise.race([
    promise.finally(() => clearTimeout(t)),
    new Promise((_, rej) => { t = setTimeout(() => rej(new WaErr(code, message, 504)), ms); }),
  ]);
}

const cleanUser = (u) => {
  const s = String(u ?? '').replace(/[^0-9A-Za-z_-]/g, '');
  if (!s) throw new WaErr('bad_request', 'user wajib diisi');
  return s;
};
const cleanPhone = (p) => {
  const d = String(p ?? '').replace(/\D/g, '');
  if (d.length < 10 || d.length > 15) throw new WaErr('bad_request', 'Nomor tidak valid. Format: 628xxxxxxxxxx');
  return d;
};

const userDir = (u) => path.join(SESSION_DIR, u);
const linkedFile = (u) => path.join(userDir(u), 'linked.json');
const isLinked = (u) => fs.existsSync(linkedFile(u));
const linkedInfo = (u) => { try { return JSON.parse(fs.readFileSync(linkedFile(u), 'utf8')); } catch { return null; } };
const removeDir = (u) => { try { fs.rmSync(userDir(u), { recursive: true, force: true }); } catch {} };

// ------------------------------------------------------------------ baileys
let B = null;
let logger;
async function loadBaileys() {
  if (B) return B;
  const mod = await import('@whiskeysockets/baileys');
  const pick = (k) => mod[k] ?? mod.default?.[k];
  B = {
    makeWASocket: typeof mod.default === 'function'
      ? mod.default
      : (mod.default?.default || mod.makeWASocket || mod.default?.makeWASocket),
    useMultiFileAuthState: pick('useMultiFileAuthState'),
    DisconnectReason: pick('DisconnectReason') || { loggedOut: 401, restartRequired: 515 },
    Browsers: pick('Browsers'),
    fetchLatestBaileysVersion: pick('fetchLatestBaileysVersion'),
  };
  try { logger = require('pino')({ level: 'silent' }); } catch { logger = undefined; }
  return B;
}

let cachedVersion = null;
async function waVersion() {
  if (cachedVersion !== null) return cachedVersion || undefined;
  try { cachedVersion = (await B.fetchLatestBaileysVersion()).version; } catch { cachedVersion = false; }
  return cachedVersion || undefined;
}

// ------------------------------------------------------------------ session
/** @type {Map<string, any>} */
const sessions = new Map();

function getSession(u) {
  let s = sessions.get(u);
  if (!s) {
    s = { user: u, sock: null, status: isLinked(u) ? 'idle' : 'none', lastUsed: Date.now(),
          waiters: [], pairing: null, retries: 0, busy: false, closingIdle: false };
    sessions.set(u, s);
  }
  return s;
}

function settleWaiters(s, err) {
  const w = s.waiters; s.waiters = [];
  for (const { resolve, reject } of w) err ? reject(err) : resolve(s);
}

function endSock(s) {
  const sock = s.sock; s.sock = null;
  if (sock) { try { sock.end(undefined); } catch {} }
}

async function startSocket(s) {
  await loadBaileys();
  if (s.sock) endSock(s);
  const u = s.user;
  const { state, saveCreds } = await B.useMultiFileAuthState(userDir(u));
  const sock = B.makeWASocket({
    auth: state,
    version: await waVersion(),
    logger,
    printQRInTerminal: false,
    browser: B.Browsers?.ubuntu ? B.Browsers.ubuntu('Chrome') : undefined,
    markOnlineOnConnect: false,
    syncFullHistory: false,
    shouldSyncHistoryMessage: () => false,   // tidak menarik riwayat chat user
    getMessage: async () => undefined,
  });
  s.sock = sock;
  s.closingIdle = false;
  if (s.status !== 'pairing') s.status = 'connecting';
  sock.ev.on('creds.update', saveCreds);
  sock.ev.on('connection.update', (up) => onConnUpdate(s, sock, up).catch((e) => log('update err', u, e?.message)));
  // Sengaja TIDAK mendengarkan messages.upsert: pesan user tidak dibaca/disimpan.
  return s;
}

async function onConnUpdate(s, sock, up) {
  if (s.sock !== sock) return; // socket lama, abaikan
  const { connection, lastDisconnect, qr } = up;
  const DR = B.DisconnectReason;

  if (qr && s.pairing && !s.pairing.requested) {
    s.pairing.requested = true;
    try {
      const code = await sock.requestPairingCode(s.pairing.phone);
      s.pairing.resolve(code);
    } catch (e) {
      s.pairing.reject(new WaErr('pair_failed', 'Gagal meminta kode pairing: ' + (e?.message || e), 502));
    }
    return;
  }

  if (connection === 'open') {
    const wasPairing = s.status === 'pairing' || !isLinked(s.user);
    s.status = 'connected'; s.retries = 0; s.lastUsed = Date.now();
    if (s.pairingTimer) { clearTimeout(s.pairingTimer); s.pairingTimer = null; }
    s.pairing = null;
    const phone = String(sock.user?.id || '').split(':')[0].split('@')[0];
    fs.writeFileSync(linkedFile(s.user), JSON.stringify({ phone, linkedAt: new Date().toISOString() }));
    if (wasPairing) log('tertaut', s.user, phone);
    settleWaiters(s);
    return;
  }

  if (connection === 'close') {
    const code = lastDisconnect?.error?.output?.statusCode;
    s.sock = null;

    if (code === DR.loggedOut) {                       // logout dari HP / ditolak
      log('logged out', s.user);
      s.status = 'logged_out'; s.pairing = null;
      removeDir(s.user);
      settleWaiters(s, new WaErr('logged_out', 'WhatsApp sudah diputus dari HP. Tautkan ulang.', 409));
      return;
    }
    if (s.closingIdle) {                               // ditutup karena lama tidak dipakai
      s.closingIdle = false; s.status = 'idle';
      return;
    }
    const linked = isLinked(s.user);
    const pairingActive = s.status === 'pairing' && s.pairing && s.pairing.requested;
    if (!linked && !pairingActive && code !== DR.restartRequired) {
      // pairing gagal/kedaluwarsa sebelum tertaut
      s.status = 'none'; s.pairing = null;
      removeDir(s.user);
      settleWaiters(s, new WaErr('not_linked', 'Pairing gagal atau kedaluwarsa. Coba lagi.', 409));
      return;
    }
    s.retries += 1;
    if (s.retries > 5) {
      s.status = 'disconnected';
      settleWaiters(s, new WaErr('timeout', 'Tidak bisa tersambung ke WhatsApp. Coba lagi nanti.', 504));
      return;
    }
    const wait = code === DR.restartRequired ? 300 : 2000 * s.retries;
    setTimeout(() => {
      if (!s.sock && (s.status === 'connecting' || s.status === 'pairing' || s.status === 'connected'))
        startSocket(s).catch((e) => log('restart err', s.user, e?.message));
    }, wait);
    if (s.status === 'connected') s.status = 'connecting';
  }
}

function waitOpen(s, ms) {
  if (s.status === 'connected' && s.sock) return Promise.resolve(s);
  const p = new Promise((resolve, reject) => s.waiters.push({ resolve, reject }));
  return withTimeout(p, ms, 'timeout', 'WhatsApp tidak merespons. Coba lagi.');
}

function activeCount() {
  let n = 0; for (const s of sessions.values()) if (s.sock) n++; return n;
}

function makeRoom(exceptUser) {
  if (activeCount() < MAX_ACTIVE) return;
  const idle = [...sessions.values()]
    .filter((s) => s.sock && !s.busy && s.status === 'connected' && s.user !== exceptUser)
    .sort((a, b) => a.lastUsed - b.lastUsed);
  if (!idle.length) throw new WaErr('server_busy', 'Server sedang penuh, coba beberapa saat lagi.', 503);
  idle[0].closingIdle = true; endSock(idle[0]); idle[0].status = 'idle';
}

async function ensureConnected(u) {
  const s = getSession(u);
  s.lastUsed = Date.now();
  if (s.status === 'connected' && s.sock) return s;
  if (!isLinked(u)) throw new WaErr('not_linked', 'WhatsApp belum ditautkan.', 409);
  if (!s.sock) { makeRoom(u); s.retries = 0; s.status = 'connecting'; await startSocket(s); }
  return waitOpen(s, 30_000);
}

// ------------------------------------------------------------------ aksi
async function doPair(u, phone) {
  const old = sessions.get(u);
  if (old) { if (old.pairingTimer) clearTimeout(old.pairingTimer); endSock(old); settleWaiters(old, new WaErr('not_linked', 'Pairing diulang.')); }
  sessions.delete(u);
  removeDir(u);
  makeRoom(u);

  const s = getSession(u);
  s.status = 'pairing';
  const codeP = new Promise((resolve, reject) => { s.pairing = { phone, requested: false, resolve, reject }; });
  await startSocket(s);
  let code;
  try {
    code = await withTimeout(codeP, 30_000, 'pair_failed', 'WhatsApp tidak memberi kode pairing. Coba lagi.');
  } catch (e) {
    endSock(s); sessions.delete(u); removeDir(u); throw e;
  }
  s.pairingTimer = setTimeout(() => {           // kode tidak dimasukkan -> batalkan
    if (s.status !== 'connected') {
      log('pairing kedaluwarsa', u);
      s.pairing = null; s.status = 'none'; endSock(s); removeDir(u); sessions.delete(u);
    }
  }, PAIR_MS);
  const c = String(code).replace(/[^0-9A-Za-z]/g, '').toUpperCase();
  return c.length === 8 ? `${c.slice(0, 4)}-${c.slice(4)}` : String(code);
}

async function doCheck(u, phones) {
  const s = await ensureConnected(u);
  if (s.busy) throw new WaErr('busy', 'Pengecekan sebelumnya belum selesai.', 429);
  s.busy = true;
  const results = [];
  try {
    for (let i = 0; i < phones.length; i += CHUNK) {
      const chunk = phones.slice(i, i + CHUNK);
      if (!s.sock) await ensureConnected(u);
      // Pantai Gading (225): akun WA lama masih memakai format 8 digit
      // (225 05 74882674 -> 225 74882674). Cek dua-duanya, terdaftar kalau salah satu ada.
      const alt = new Map();
      for (const p of chunk) {
        if (p.startsWith('2250') && p.length === 13) alt.set('225' + p.slice(5), p);
      }
      const query = [...chunk, ...alt.keys()];
      const res = await withTimeout(
        s.sock.onWhatsApp(...query.map((p) => `${p}@s.whatsapp.net`)),
        30_000, 'timeout', 'WhatsApp tidak merespons saat mengecek.');
      // WhatsApp kadang menjawab dengan JID format lain dari nomor yang dicek
      // (mis. Pantai Gading 225 05xxxxxxxx -> 225 xxxxxxxx, Meksiko 52 -> 521, Brasil digit 9).
      // Jadi cocokkan persis dulu, kalau tidak ada cocokkan kode negara + 8 digit terakhir.
      const exists = new Set();
      for (const r of res || []) {
        if (!r || !r.exists) continue;
        const j = String(r.jid || '').split('@')[0].split(':')[0];
        if (chunk.includes(j)) { exists.add(j); continue; }
        if (alt.has(j)) { exists.add(alt.get(j)); continue; }
        const hit = chunk.find((p) => !exists.has(p) && p.slice(-8) === j.slice(-8) && p.slice(0, 2) === j.slice(0, 2));
        if (hit) exists.add(hit);
      }
      for (const p of chunk) results.push({ phone: p, exists: exists.has(p) });
      if (i + CHUNK < phones.length) await sleep(CHUNK_DELAY);
    }
  } finally {
    s.busy = false; s.lastUsed = Date.now();
  }
  const yes = results.filter((r) => r.exists).length;
  console.log(`[check] user ${u}: ${results.length} nomor, ${yes} terdaftar, ${results.length - yes} tidak`);
  return results;
}

async function doLogout(u) {
  const s = sessions.get(u);
  if (s) {
    if (s.pairingTimer) clearTimeout(s.pairingTimer);
    const sock = s.sock; s.sock = null; s.closingIdle = true;
    if (sock) { try { if (isLinked(u)) await withTimeout(sock.logout(), 10_000, 'timeout', ''); } catch {} try { sock.end(undefined); } catch {} }
    settleWaiters(s, new WaErr('not_linked', 'WhatsApp diputus.'));
  }
  sessions.delete(u);
  removeDir(u);
}

function statusOf(u) {
  const s = sessions.get(u);
  const info = linkedInfo(u);
  let st = s ? s.status : (info ? 'idle' : 'none');
  if (st === 'logged_out' && info) st = 'idle';
  return { status: st, phone: info?.phone || null };
}

// idle sweeper
setInterval(() => {
  const now = Date.now();
  for (const s of sessions.values()) {
    if (s.sock && s.status === 'connected' && !s.busy && now - s.lastUsed > IDLE_MS) {
      s.closingIdle = true; endSock(s); s.status = 'idle';
    }
  }
}, 30_000).unref();

// ------------------------------------------------------------------ http
function readJson(req) {
  return new Promise((resolve, reject) => {
    let data = '';
    req.on('data', (c) => { data += c; if (data.length > 1e6) { reject(new WaErr('bad_request', 'Body terlalu besar')); req.destroy(); } });
    req.on('end', () => { if (!data) return resolve({}); try { resolve(JSON.parse(data)); } catch { reject(new WaErr('bad_request', 'JSON tidak valid')); } });
    req.on('error', reject);
  });
}

function send(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  try {
    if (SECRET && req.headers['x-wa-secret'] !== SECRET) throw new WaErr('unauthorized', 'Secret salah', 401);
    const url = new URL(req.url, 'http://x');
    const route = `${req.method} ${url.pathname}`;
    if (route === 'GET /health') return send(res, 200, { ok: true, active: activeCount(), sessions: sessions.size });
    if (route === 'GET /status') return send(res, 200, statusOf(cleanUser(url.searchParams.get('user'))));
    if (req.method !== 'POST') throw new WaErr('not_found', 'Endpoint tidak ada', 404);
    const body = await readJson(req);
    if (route === 'POST /pair') return send(res, 200, { code: await doPair(cleanUser(body.user), cleanPhone(body.phone)) });
    if (route === 'POST /logout') { await doLogout(cleanUser(body.user)); return send(res, 200, { ok: true }); }
    if (route === 'POST /check') {
      const phones = [...new Set((Array.isArray(body.phones) ? body.phones : []).map((p) => String(p).replace(/\D/g, '')).filter((p) => p.length >= 10 && p.length <= 15))];
      if (!phones.length) throw new WaErr('bad_request', 'Tidak ada nomor valid');
      if (phones.length > MAX_PHONES) throw new WaErr('bad_request', `Maksimal ${MAX_PHONES} nomor`);
      return send(res, 200, { results: await doCheck(cleanUser(body.user), phones) });
    }
    throw new WaErr('not_found', 'Endpoint tidak ada', 404);
  } catch (e) {
    if (!(e instanceof WaErr)) log('error', e?.stack || e);
    const err = e instanceof WaErr ? e : new WaErr('internal', 'Kesalahan server: ' + (e?.message || e), 500);
    send(res, err.http, { error: err.code, message: err.message });
  }
});

server.listen(PORT, HOST, () => log(`WA service jalan di http://${HOST}:${PORT}  (session: ${SESSION_DIR})`));

function shutdown() {
  log('berhenti…');
  for (const s of sessions.values()) { s.closingIdle = true; endSock(s); }
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000).unref();
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
process.on('unhandledRejection', (e) => log('unhandledRejection', e?.message || e));
