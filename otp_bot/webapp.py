"""Telegram Mini App (v1): halaman web kecil yang dibuka dari dalam Telegram.

Isi: nomor aktif + OTP + status WhatsApp, dan profil + link referral milik pengguna itu sendiri.

Keamanan:
- Setiap permintaan API wajib membawa initData dari Telegram. Tanda tangannya diverifikasi memakai token bot,
  jadi hanya pengguna Telegram yang sah yang bisa membaca datanya sendiri. Data orang lain tidak pernah dikirim.
- Token bot tidak pernah dikirim ke halaman.
"""
import hashlib
import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl

log = logging.getLogger("webapp")

MAX_AGE = 24 * 3600  # initData dianggap sah maksimal 24 jam sejak dibuat Telegram


def verify_init_data(init_data: str, bot_token: str, max_age: int = MAX_AGE, now: float | None = None) -> dict | None:
    """Data user (dict) kalau tanda tangan initData valid dan belum kedaluwarsa; selain itu None."""
    if not init_data or not bot_token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    their_hash = pairs.pop("hash", None)
    if not their_hash:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    ours = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(ours, their_hash):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if (now if now is not None else time.time()) - auth_date > max_age:
        return None
    try:
        user = json.loads(pairs.get("user", ""))
    except ValueError:
        return None
    return user if isinstance(user, dict) and "id" in user else None


PAGE = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>NUMBER.ATENKA</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Sora:wght@400;600;700;800&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --abyss: #0b0820; --violet: #7c5cff; --lagoon: #4fe3ff; --rose: #ff5fa8;
    --sunrise: #ffc86b; --signal: #3ddc97; --ember: #ff5d73;
    --ink: #f6f4ff; --ink-2: rgba(246,244,255,.8); --ink-3: rgba(246,244,255,.58);
    --edge: rgba(255,255,255,.2);
    --orb-4: var(--sunrise);
  }
  body.has-otp { --orb-4: var(--signal); }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  /* Background hanya di html. Kalau body juga diberi warna solid, body menutupi lingkaran warna di .bg. */
  html { background: var(--abyss); }
  body {
    margin: 0; min-height: 100vh; color: var(--ink);
    font-family: "Sora", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    font-variant-numeric: tabular-nums; -webkit-font-smoothing: antialiased;
    padding-bottom: 200px;
  }
  button, input { font-family: inherit; }
  button:focus-visible, input:focus-visible { outline: 2px solid var(--lagoon); outline-offset: 3px; }

  .bg { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none;
    background: linear-gradient(180deg, #0f0b2e 0%, var(--abyss) 60%, #07061a 100%); }
  .orb { position: absolute; border-radius: 50%; opacity: .9; will-change: transform;
    animation: drift 22s ease-in-out infinite alternate; }
  .o1 { width: 360px; height: 360px; left: -120px; top: -90px; background: radial-gradient(closest-side, var(--violet) 30%, transparent 100%); opacity: .95; }
  .o2 { width: 340px; height: 340px; right: -140px; top: 90px; background: radial-gradient(closest-side, var(--lagoon) 30%, transparent 100%); opacity: .8; animation-duration: 26s; }
  .o3 { width: 320px; height: 320px; left: 10%; bottom: -150px; background: radial-gradient(closest-side, var(--rose) 30%, transparent 100%); opacity: .85; animation-duration: 24s; }
  .o4 { width: 220px; height: 220px; right: 4%; bottom: 18%; background: radial-gradient(closest-side, var(--orb-4) 30%, transparent 100%); opacity: .7;
    animation-duration: 30s; }
  @keyframes drift { from { transform: translate3d(0,0,0) scale(1); } to { transform: translate3d(26px,-34px,0) scale(1.1); } }

  .wrap { padding: 0 16px; }
  .top { display: flex; align-items: center; gap: 12px; padding: 18px 16px 6px; }
  .avatar { width: 46px; height: 46px; border-radius: 16px; flex: none; color: #fff; font-weight: 800; font-size: 19px;
    display: flex; align-items: center; justify-content: center;
    background: linear-gradient(140deg, var(--lagoon), var(--violet) 55%, var(--rose));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.5), 0 10px 28px rgba(124,92,255,.5); }
  .who { flex: 1; min-width: 0; }
  .who b { display: block; font-size: 16px; font-weight: 800; letter-spacing: -.01em; }
  .who span { display: block; font-size: 12.5px; color: var(--ink-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-top: 2px; }

  .sec { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 24px 0 12px; font-weight: 700; font-size: 16px; letter-spacing: -.01em; }
  .sec small { color: var(--ink); font-weight: 600; font-size: 12px; padding: 5px 12px; border-radius: 999px; max-width: 62%;
    background: rgba(255,255,255,.12); border: 1px solid var(--edge); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .more { color: #c9f7ff; font-size: 13px; font-weight: 700; padding: 5px 12px; border-radius: 999px;
    background: rgba(79,227,255,.14); border: 1px solid rgba(79,227,255,.4); }

  .card { position: relative; isolation: isolate; overflow: hidden; margin-bottom: 12px; padding: 16px; border-radius: 26px;
    background: linear-gradient(150deg, rgba(255,255,255,.22) 0%, rgba(255,255,255,.06) 50%, rgba(255,255,255,.1) 100%);
    border: 1px solid var(--edge);
    box-shadow: 0 18px 40px rgba(6,4,28,.42), inset 0 1px 0 rgba(255,255,255,.36), inset 0 -1px 0 rgba(255,255,255,.05); }
  .card::before { content: ""; position: absolute; inset: 0; z-index: -1; border-radius: inherit; pointer-events: none;
    background: linear-gradient(118deg, rgba(255,255,255,.2) 0%, rgba(255,255,255,0) 34%); }
  .card.ok { border-color: rgba(61,220,151,.5); box-shadow: 0 18px 40px rgba(6,4,28,.42), 0 0 28px rgba(61,220,151,.22), inset 0 1px 0 rgba(255,255,255,.36); }
  .card.no { border-color: rgba(255,93,115,.45); box-shadow: 0 18px 40px rgba(6,4,28,.42), 0 0 28px rgba(255,93,115,.16), inset 0 1px 0 rgba(255,255,255,.3); }

  .numrow { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .num { font-size: 18px; font-weight: 700; letter-spacing: .02em; word-break: break-all; }
  .badge { display: inline-flex; align-items: center; gap: 6px; margin-top: 10px; padding: 5px 11px; border-radius: 999px;
    font-size: 12px; font-weight: 600; color: var(--ink-2); background: rgba(255,255,255,.12); border: 1px solid var(--edge); }
  .badge.ok { color: #d4ffe9; background: rgba(61,220,151,.2); border-color: rgba(61,220,151,.55); box-shadow: 0 0 16px rgba(61,220,151,.3); }
  .badge.no { color: #ffd6dc; background: rgba(255,93,115,.2); border-color: rgba(255,93,115,.55); box-shadow: 0 0 16px rgba(255,93,115,.25); }
  .status { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 13px; font-weight: 600; color: var(--sunrise); }
  .status.otp { font-size: 15px; font-weight: 700; color: var(--signal); }
  .otpcode { margin-top: 6px; font-size: 30px; font-weight: 800; letter-spacing: 4px;
    background: linear-gradient(92deg, #b6ffe0, var(--signal) 45%, var(--lagoon));
    -webkit-background-clip: text; background-clip: text; color: transparent; }

  .actions { display: flex; gap: 10px; margin-top: 14px; }
  .pill { flex: 1; display: flex; align-items: center; justify-content: center; gap: 6px; padding: 12px 10px; border-radius: 16px;
    border: 1px solid rgba(255,255,255,.28); color: #fff; font-weight: 700; font-size: 14px;
    background: linear-gradient(145deg, rgba(255,255,255,.26), rgba(255,255,255,.07));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.42), 0 8px 18px rgba(6,4,28,.28);
    transition: transform .12s ease; }
  .pill.red { background: linear-gradient(145deg, #ff8d9b 0%, var(--ember) 100%); border-color: rgba(255,255,255,.4);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.5), 0 10px 26px rgba(255,93,115,.42); }
  .pill.armed { color: #1b1230; background: linear-gradient(145deg, #ffe08a, var(--sunrise) 60%, #ff9f5a);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.6), 0 10px 26px rgba(255,159,90,.45); }
  .pill.fit { flex: none; }
  .icon-btn { width: 44px; height: 44px; flex: none; padding: 0; border-radius: 16px; color: #fff;
    display: flex; align-items: center; justify-content: center; border: 1px solid rgba(255,255,255,.28);
    background: linear-gradient(145deg, rgba(255,255,255,.28), rgba(255,255,255,.07));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.42); transition: transform .12s ease; }
  .pill:active, .tile:active, .country:active, .cta:active, .chip:active, .icon-btn:active, .more:active { transform: scale(.97); }

  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 12px; }
  .grid3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; margin-top: 12px; }
  .tile { --c: var(--violet); position: relative; isolation: isolate; overflow: hidden; width: 100%; padding: 15px 8px; border-radius: 22px;
    border: 1px solid var(--edge); color: #fff; font-weight: 700; font-size: 13px; text-align: center;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px;
    background: linear-gradient(150deg, rgba(255,255,255,.22), rgba(255,255,255,.05));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.34), 0 10px 24px rgba(6,4,28,.3); transition: transform .12s ease; }
  .tile::before { content: ""; position: absolute; z-index: -1; top: -34px; right: -34px; width: 110px; height: 110px; border-radius: 50%;
    background: radial-gradient(closest-side, var(--c) 10%, transparent 100%); opacity: .8; pointer-events: none; }
  .grid3 .tile:nth-child(1) { --c: var(--lagoon); }
  .grid3 .tile:nth-child(2) { --c: var(--rose); }
  .grid3 .tile:nth-child(3) { --c: var(--sunrise); }

  .cta { width: 100%; margin-top: 12px; padding: 15px; border: 0; border-radius: 18px; color: #120c2c;
    font-weight: 800; font-size: 15px; letter-spacing: -.01em;
    background: linear-gradient(110deg, var(--lagoon), #b89bff 50%, var(--rose));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.6), 0 14px 32px rgba(124,92,255,.42); transition: transform .12s ease; }

  .empty { text-align: center; padding: 30px 18px; }
  .empty .hg { font-size: 46px; margin-bottom: 10px; }
  .empty b { display: block; margin-bottom: 6px; font-size: 17px; font-weight: 800; }
  .empty p { margin: 0 0 6px; color: var(--ink-2); font-size: 13.5px; line-height: 1.55; }
  .empty .cta { margin-top: 16px; }

  .seg { display: flex; padding: 5px; margin: 6px 0 14px; border-radius: 20px; background: rgba(255,255,255,.1); border: 1px solid var(--edge); }
  .seg button { flex: 1; padding: 11px; border: 0; border-radius: 15px; background: none; color: var(--ink-2); font-weight: 700; font-size: 14px; }
  .seg button.on { color: #fff; background: linear-gradient(135deg, var(--violet), var(--rose));
    box-shadow: 0 8px 22px rgba(124,92,255,.45), inset 0 1px 0 rgba(255,255,255,.4); }

  .chips { display: flex; gap: 10px; overflow-x: auto; padding: 4px 16px 8px; margin: 0 -16px 10px; scrollbar-width: none; }
  .chips::-webkit-scrollbar { display: none; }
  .chip { flex: none; padding: 10px 16px; border: 1px solid var(--edge); border-radius: 999px; color: #fff; font-weight: 700; font-size: 14px;
    background: rgba(255,255,255,.12);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.3); transition: transform .12s ease; }
  .chip.on { border-color: rgba(255,255,255,.4); background: linear-gradient(135deg, var(--violet), var(--rose));
    box-shadow: 0 8px 20px rgba(124,92,255,.4), inset 0 1px 0 rgba(255,255,255,.45); }

  .search { width: 100%; margin-bottom: 12px; padding: 14px 16px; border-radius: 18px; border: 1px solid var(--edge); outline: none;
    background: rgba(255,255,255,.12); color: #fff; font-size: 15px;
    box-shadow: inset 0 1px 0 rgba(255,255,255,.25); }
  .search:focus { border-color: rgba(79,227,255,.75); box-shadow: 0 0 0 4px rgba(79,227,255,.18), inset 0 1px 0 rgba(255,255,255,.25); }
  .search::placeholder { color: var(--ink-3); }

  .list { display: flex; flex-direction: column; gap: 10px; }
  .country { display: flex; align-items: center; gap: 14px; width: 100%; padding: 12px 16px 12px 12px; border-radius: 22px;
    border: 1px solid var(--edge); color: #fff; font-size: 15px; text-align: left;
    background: linear-gradient(150deg, rgba(255,255,255,.2), rgba(255,255,255,.05));
    box-shadow: inset 0 1px 0 rgba(255,255,255,.3), 0 8px 20px rgba(6,4,28,.25); transition: transform .12s ease; }
  .country .fl { flex: none; width: 44px; height: 44px; display: flex; align-items: center; justify-content: center; font-size: 22px;
    border-radius: 15px; background: rgba(255,255,255,.14); border: 1px solid rgba(255,255,255,.22); }
  .country .n { flex: 1; font-weight: 700; }
  .country .s { white-space: nowrap; padding: 5px 11px; border-radius: 999px; color: #d2f8ff; font-size: 12px; font-weight: 700;
    background: rgba(79,227,255,.16); border: 1px solid rgba(79,227,255,.4); }

  .hint { margin: 0 0 12px; color: var(--ink-2); font-size: 13px; line-height: 1.6; }
  .card .hint { margin-bottom: 0; }
  .statnum { font-size: 28px; font-weight: 800; color: #c9f7ff; text-shadow: 0 0 18px rgba(79,227,255,.6); }
  .statlbl { margin-top: 2px; color: var(--ink-2); font-size: 12px; font-weight: 600; }
  .link { margin: 0 0 8px; padding: 12px 14px; border-radius: 16px; border: 1px solid var(--edge); background: rgba(6,4,28,.35);
    color: var(--ink); font-size: 12.5px; word-break: break-all; }
  .help-t { margin-bottom: 6px; font-size: 15px; font-weight: 800; }
  .linkbtn { display: inline-flex; align-items: center; gap: 6px; margin-top: 10px; padding: 6px 12px; border-radius: 999px;
    border: 1px solid rgba(79,227,255,.5); background: rgba(79,227,255,.14); color: #d6f8ff; font-size: 12px; font-weight: 700; }
  .wa-code { margin: 14px 0 10px; font-size: 32px; font-weight: 800; letter-spacing: 6px; text-align: center;
    background: linear-gradient(90deg, var(--lagoon), #ffb3d6); -webkit-background-clip: text; background-clip: text; color: transparent; }

  nav.bottom { position: fixed; left: 12px; right: 12px; bottom: calc(12px + env(safe-area-inset-bottom)); z-index: 5;
    display: flex; justify-content: space-around; align-items: center; padding: 8px 10px; border-radius: 32px;
    background: linear-gradient(150deg, rgba(74,58,150,.94), rgba(20,14,58,.96));
    border: 1px solid rgba(255,255,255,.26);
    box-shadow: 0 22px 44px rgba(6,4,28,.6), inset 0 1px 0 rgba(255,255,255,.4); }
  nav.bottom button { flex: 1; padding: 6px 0; border: 0; background: none; color: var(--ink-3);
    display: flex; flex-direction: column; align-items: center; gap: 4px; font-size: 11px; font-weight: 600; }
  nav.bottom button .ic { font-size: 20px; line-height: 1; transition: transform .2s ease, filter .2s ease; }
  nav.bottom button.on { color: #fff; }
  nav.bottom button.on .ic { transform: translateY(-2px); }
  nav.bottom .plus { flex: 0 0 auto; width: 62px; height: 62px; margin: -22px 6px 0; padding: 0; border: 0; border-radius: 50%;
    display: flex; align-items: center; justify-content: center; font-size: 34px; font-weight: 300; line-height: 1; color: #120c2c;
    background: linear-gradient(145deg, var(--lagoon) 0%, #b89bff 55%, var(--rose) 100%);
    box-shadow: 0 14px 30px rgba(124,92,255,.6), inset 0 1px 0 rgba(255,255,255,.6); }

  /* Pemutar musik: bilah kecil di atas navigasi bawah. Tanpa backdrop-filter agar tetap halus. */
  .music { position: fixed; left: 12px; right: 12px; bottom: calc(96px + env(safe-area-inset-bottom)); z-index: 4;
    display: block; padding: 8px 10px 8px 12px; border-radius: 22px;
    background: linear-gradient(120deg, rgba(124,92,255,.62), rgba(79,227,255,.3) 55%, rgba(255,95,168,.42));
    border: 1px solid rgba(255,255,255,.3);
    box-shadow: 0 16px 34px rgba(6,4,28,.55), inset 0 1px 0 rgba(255,255,255,.4); }
  .mu-row { display: flex; align-items: center; gap: 8px; }
  .mu-embed { margin-top: 8px; }
  .mu-embed iframe { display: block; width: 100%; height: 80px; border: 0; border-radius: 14px; }
  .mu-btn[hidden] { display: none; }
  .mu-note { font-size: 22px; line-height: 1; flex: 0 0 auto; }
  .mu-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
  .mu-info b { font-size: 14px; font-weight: 800; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .mu-info span { font-size: 12px; color: var(--ink-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .mu-btn { flex: 0 0 auto; width: 38px; height: 38px; padding: 0; border-radius: 50%; border: 1px solid rgba(255,255,255,.3);
    background: rgba(255,255,255,.16); color: #fff; font-size: 15px; line-height: 1; display: flex; align-items: center; justify-content: center; }
  .mu-btn:disabled { opacity: .4; }
  .mu-play { width: 46px; height: 46px; border: 0; color: #120c2c;
    background: linear-gradient(145deg, var(--lagoon) 0%, #b89bff 55%, var(--rose) 100%);
    box-shadow: 0 8px 18px rgba(124,92,255,.5), inset 0 1px 0 rgba(255,255,255,.6); }

  .toast { position: fixed; left: 50%; bottom: 120px; z-index: 6; transform: translateX(-50%); max-width: 88%; padding: 12px 18px;
    border-radius: 18px; border: 1px solid rgba(255,255,255,.26); background: rgba(18,12,44,.94); color: #fff;
    font-size: 14px; font-weight: 600; text-align: center; opacity: 0; pointer-events: none; transition: opacity .2s ease;
    box-shadow: 0 16px 36px rgba(6,4,28,.55); }
  .toast.show { opacity: 1; }

  details.diag { margin: 22px 16px 0; color: var(--ink-3); font-size: 12px; }
  #diag { margin-top: 6px; font-size: 11px; white-space: pre-wrap; }

  @media (prefers-reduced-motion: reduce) {
    .orb { animation: none; }
    .o4 { transition: none; }
    .tile, .pill, .country, .cta, .chip, .icon-btn { transition: none; }
  }
</style>
</head>
<body>
<div class="bg" aria-hidden="true"><span class="orb o1"></span><span class="orb o2"></span><span class="orb o3"></span><span class="orb o4"></span></div>
<div class="top">
  <div class="avatar">N</div>
  <div class="who"><b>NUMBER.ATENKA</b><span id="sub">Memuat…</span></div>
</div>
<main class="wrap" id="view"></main>
<details class="diag"><summary>Diagnosa</summary><div id="diag"></div></details>
<nav class="bottom">
  <button id="t-home" class="on"><span class="ic">🏠</span>Beranda</button>
  <button id="t-otp"><span class="ic">✉️</span>OTP</button>
  <button id="t-take" class="plus" aria-label="Ambil nomor">+</button>
  <button id="t-help"><span class="ic">❓</span>Bantuan</button>
  <button id="t-prof"><span class="ic">👤</span>Profil</button>
</nav>
<section id="music" class="music" aria-label="Pemutar musik">
  <div class="mu-row">
    <div class="mu-note" aria-hidden="true">🎵</div>
    <div class="mu-info"><b id="mu-title">Belum ada lagu</b><span id="mu-sub">Pemilik belum menambahkan lagu</span></div>
    <button id="mu-prev" class="mu-btn" aria-label="Lagu sebelumnya">⏮</button>
    <button id="mu-play" class="mu-btn mu-play" aria-label="Putar" disabled>▶</button>
    <button id="mu-next" class="mu-btn" aria-label="Lagu berikutnya">⏭</button>
  </div>
  <div id="mu-embed" class="mu-embed" hidden></div>
</section>
<div id="toast" class="toast"></div>
<script>
// Alamat server API. Biarkan kosong kalau halaman ini dijalankan dari server bot.
// Kalau halaman dihosting terpisah, isi alamat server bot, misalnya "https://numberatenka27.kiospanel.my.id".
const API = "";
const tg = window.Telegram && window.Telegram.WebApp;
if (tg) {
  try { tg.ready(); tg.expand(); } catch (e) {}
  try { tg.setHeaderColor("#0b0820"); tg.setBackgroundColor("#0b0820"); } catch (e) {}
}
// Data login Telegram: pakai tg.initData; kalau kosong, ambil dari alamat halaman (#tgWebAppData=...)
function readInitData() {
  if (tg && tg.initData) return tg.initData;
  const m = /[#&?]tgWebAppData=([^&]*)/.exec(window.location.hash || "") || /[#&?]tgWebAppData=([^&]*)/.exec(window.location.search || "");
  if (!m) return "";
  try { return decodeURIComponent(m[1]); } catch (e) { return ""; }
}
const initData = readInitData();
const ICON_COPY = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>';
let data = null;
let lastDataJson = "";   // untuk melewati render ulang kalau data dari server sama
let tab = "home";
let otpSeg = "kode";
let catalog = null;
let catalogState = "idle";   // idle | loading | ok | failed
let pickedService = null;
let countryFilter = "";

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 1400);
}
function copy(text) {
  const done = () => toast("Disalin: " + text);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, () => fallbackCopy(text, done));
  } else { fallbackCopy(text, done); }
}
function fallbackCopy(text, done) {
  const ta = document.createElement("textarea");
  ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); done(); } catch (e) { toast("Gagal menyalin"); }
  document.body.removeChild(ta);
}
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}
function setSub(t) { document.getElementById("sub").textContent = t; }
function waBadge(st) {
  if (st === true) return ["ok", "✓ Terdaftar WhatsApp"];
  if (st === false) return ["no", "✕ Tidak terdaftar WhatsApp"];
  return ["", "WhatsApp belum dicek"];
}
function secHead(left, right, onRight) {
  const h = el("div", "sec");
  h.appendChild(el("span", "", left));
  if (right) {
    if (onRight) { const b = el("button", "more", right); b.onclick = onRight; h.appendChild(b); }
    else h.appendChild(el("small", "", right));
  }
  return h;
}
function emptyBox(icon, title, text, btnLabel, onBtn) {
  const box = el("div", "card empty");
  box.appendChild(el("div", "hg", icon));
  box.appendChild(el("b", "", title));
  box.appendChild(el("p", "", text));
  if (btnLabel) { const b = el("button", "cta", btnLabel); b.onclick = onBtn; box.appendChild(b); }
  return box;
}
function statTile(v, label) {
  const t = el("div", "tile");
  const w = el("div");
  w.appendChild(el("div", "statnum", String(v)));
  w.appendChild(el("div", "statlbl", label));
  t.appendChild(w);
  return t;
}
function otpCard(n) {
  const c = el("div", "card");
  const row = el("div", "numrow");
  const left = el("div");
  left.appendChild(el("div", "num", n.number));
  left.appendChild(el("div", "otpcode", n.otp));
  row.appendChild(left);
  const b = el("button", "pill fit", "Salin kode");
  b.onclick = () => copy(n.otp);
  row.appendChild(b);
  c.appendChild(row);
  return c;
}
function twoTap(btn, label, onConfirm) {
  let armed = false;   // tekan dua kali: dipakai untuk Hapus nomor yang sudah dapat OTP
  btn.onclick = () => {
    if (!armed) {
      armed = true; btn.textContent = "Yakin?"; btn.classList.add("armed");
      setTimeout(() => { armed = false; btn.textContent = label; btn.classList.remove("armed"); }, 4000);
      return;
    }
    onConfirm();
  };
}
function numberCard(n) {
  const card = el("div", "card");
  const row = el("div", "numrow");
  row.appendChild(el("div", "num", n.number));
  const cp = el("button", "icon-btn");
  cp.innerHTML = ICON_COPY;
  cp.setAttribute("aria-label", "Salin nomor");
  cp.onclick = () => copy(n.number);
  row.appendChild(cp);
  card.appendChild(row);
  if (data.wa_linked) {
    const wa = waBadge(n.wa);
    card.appendChild(el("span", "badge " + wa[0], wa[1]));
    if (n.wa === true) card.classList.add("ok");
    else if (n.wa === false) card.classList.add("no");
  } else {
    const lk = el("button", "linkbtn", "Hubungkan WA checker");
    lk.onclick = () => goTab("home");
    card.appendChild(lk);
  }
  const acts = el("div", "actions");
  if (n.otp) {
    card.appendChild(el("div", "otpcode", n.otp));
    const b = el("button", "pill", "Salin kode");
    b.onclick = () => copy(n.otp);
    acts.appendChild(b);
  } else {
    card.appendChild(el("div", "status", "⏳ Menunggu OTP…"));
    const g = el("button", "pill", "⟳ Ganti");
    g.onclick = () => replaceNumber(n.number);
    acts.appendChild(g);
  }
  const h = el("button", "pill red", "🗑 Hapus");
  if (n.otp) twoTap(h, "🗑 Hapus", () => removeNumber(n.number));   // sudah ada OTP: harus dikonfirmasi
  else h.onclick = () => removeNumber(n.number);
  acts.appendChild(h);
  card.appendChild(acts);
  return card;
}

function showDiag() {
  const lines = [
    "Diagnosa (kirim ini kalau masih error):",
    "window.Telegram ada: " + (!!window.Telegram),
    "tg.WebApp ada: " + (!!tg),
    "tg.platform: " + (tg ? tg.platform : "-"),
    "tg.version: " + (tg ? tg.version : "-"),
    "initData panjang: " + (initData ? initData.length : 0),
    "location.hash panjang: " + (window.location.hash || "").length,
    "location.search panjang: " + (window.location.search || "").length,
    "User-Agent: " + navigator.userAgent.slice(0, 80),
  ];
  document.getElementById("diag").textContent = lines.join("\\n");
}
function offlineCard(onRetry) {
  const c = el("div", "card");
  c.appendChild(el("b", "", "Bot sedang offline"));
  c.appendChild(el("div", "hint", "Layanan NUMBER.ATENKA sedang tidak bisa dihubungi. Coba lagi dalam beberapa menit."));
  const b = el("button", "cta", "Coba lagi");
  b.onclick = () => { toast("Mencoba lagi…"); onRetry(); };
  c.appendChild(b);
  return c;
}
async function load() {
  const view = document.getElementById("view");
  showDiag();
  if (!tg) { setSub("Dibuka di luar Telegram"); view.replaceChildren(el("div", "card", "Buka halaman ini lewat tombol Mini App di dalam Telegram (script Telegram tidak termuat).")); return; }
  if (!initData) { setSub("Belum terhubung"); view.replaceChildren(el("div", "card", "Telegram tidak mengirim data login (kode: no_init_data). Tutup lalu buka lagi lewat tombol di bot.")); return; }
  try {
    const r = await fetch(API + "/api/me", { headers: { "X-Init-Data": initData } });
    if (r.status === 403) { setSub("Belum tersedia"); view.replaceChildren(el("div", "card", "Halaman ini belum tersedia untuk akunmu.")); return; }
    if (r.status === 401) {
      let code = "unauthorized";
      try { code = (await r.json()).error || code; } catch (e) {}
      setSub("Login ditolak");
      view.replaceChildren(el("div", "card", "Login Telegram ditolak (kode: " + code + "). Tutup Mini App lalu buka lagi lewat tombol di bot."));
      return;
    }
    if (!r.ok) throw new Error("status " + r.status);
    const fresh = await r.json();
    const json = JSON.stringify(fresh);
    const changed = json !== lastDataJson;
    data = fresh;
    if (changed) { lastDataJson = json; render(); }
  } catch (e) {
    if (data) toast("Koneksi putus, mencoba lagi…");
    else { setSub("Offline"); view.replaceChildren(offlineCard(load)); }
  }
}

let waPhone = "";
let waCode = "";
let waTimer = null;
let waSince = 0;
function waCardEl() {
  const c = el("div", "card");
  c.id = "waCard";
  c.appendChild(el("b", "", "📲 Hubungkan WA Checker"));
  c.appendChild(el("div", "hint", "Tautkan WhatsApp kamu dulu. Setelah itu, nomor yang terdaftar WhatsApp akan ditandai."));
  if (!waCode) {
    const inp = el("input", "search");
    inp.placeholder = "Nomor WhatsApp, contoh 6281234567890";
    inp.inputMode = "tel";
    inp.value = waPhone;
    inp.oninput = () => { waPhone = inp.value; };
    c.appendChild(inp);
    const b = el("button", "cta", "Minta kode pairing");
    b.onclick = () => waRequestCode();
    c.appendChild(b);
  } else {
    c.appendChild(el("div", "wa-code", waCode));
    c.appendChild(el("div", "hint", "Di HP: buka WhatsApp → Perangkat tertaut → Tautkan dengan nomor telepon → masukkan kode di atas."));
    c.appendChild(el("div", "status", "⏳ Menunggu kode dimasukkan…"));
    const cancel = el("button", "pill", "Batal");
    cancel.style.marginTop = "10px";
    cancel.onclick = () => waStop();
    c.appendChild(cancel);
  }
  return c;
}
async function waRequestCode() {
  const phone = waPhone.trim();
  if (!phone) { toast("Isi nomor WhatsApp dulu."); return; }
  toast("Meminta kode…");
  try {
    const r = await fetch(API + "/api/wa_pair", {
      method: "POST",
      headers: { "X-Init-Data": initData, "Content-Type": "application/json" },
      body: JSON.stringify({ phone: phone }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) { waCode = j.code; waStartPoll(); render(); }
    else { toast(j.error || "Gagal meminta kode"); }
  } catch (e) {
    toast("Gagal menghubungi server");
  }
}
function waStartPoll() {
  clearInterval(waTimer);
  waSince = Date.now();
  waTimer = setInterval(waCheck, 3000);
}
function waStop() {
  clearInterval(waTimer); waTimer = null; waCode = "";
  render();
}
async function waCheck() {
  if (Date.now() - waSince > 180000) { waStop(); toast("Kode kedaluwarsa. Minta kode baru."); return; }
  try {
    const r = await fetch(API + "/api/wa_status", { headers: { "X-Init-Data": initData } });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.linked) { waStop(); toast("WhatsApp tertaut."); await load(); }
  } catch (e) {}
}
async function replaceAll() {
  toast("Mengganti semua nomor…");
  try {
    const r = await fetch(API + "/api/replace_all", {
      method: "POST",
      headers: { "X-Init-Data": initData, "Content-Type": "application/json" },
      body: "{}",
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) {
      data = j.data; render();
      toast(j.replaced < j.wanted ? "Diganti " + j.replaced + " dari " + j.wanted + " nomor (stok terbatas)." : "Semua nomor diganti.");
    } else { toast(j.error || "Gagal mengganti nomor"); }
  } catch (e) {
    toast("Gagal menghubungi server");
  }
}
function renderHome() {
  const wrap = document.createDocumentFragment();
  if (!data.wa_linked) wrap.appendChild(waCardEl());
  const s = data.session;
  if (!s) {
    wrap.appendChild(emptyBox("⌛", "Belum ada nomor aktif", "Ambil nomor dulu. Kode OTP akan langsung muncul di sini dan juga dikirim ke chat bot.", "+ Ambil nomor", () => goTab("take")));
    return wrap;
  }
  wrap.appendChild(secHead("📱 Nomor aktif (" + data.numbers.length + ")", s.label));
  if (!data.numbers.length) wrap.appendChild(el("div", "card hint", "Belum ada nomor di sesi ini."));
  for (const n of data.numbers) wrap.appendChild(numberCard(n));
  const g = el("div", "grid3");
  const t1 = el("button", "tile", "🌐 Negara"); t1.onclick = () => goTab("take");
  const t2 = el("button", "tile", "⟳ Ganti semua"); t2.onclick = () => replaceAll();
  const t3 = el("button", "tile", "📋 Salin semua"); t3.onclick = () => copy(data.numbers.map(n => n.number).join("\\n"));
  g.append(t1, t2, t3);
  wrap.appendChild(g);
  wrap.appendChild(secHead("🔔 OTP Langsung", "semua ›", () => goTab("otp")));
  const otps = data.numbers.filter(n => n.otp);
  if (!otps.length) wrap.appendChild(emptyBox("⏳", "Menunggu kode pertama Anda", "Kode muncul di sini begitu tiba.", "", null));
  else for (const n of otps.slice(0, 3)) wrap.appendChild(otpCard(n));
  return wrap;
}

function renderOtp() {
  const wrap = document.createDocumentFragment();
  const seg = el("div", "seg");
  const a = el("button", otpSeg === "kode" ? "on" : "", "Kode");
  const b = el("button", otpSeg === "nomor" ? "on" : "", "Nomor");
  a.onclick = () => { otpSeg = "kode"; render(); };
  b.onclick = () => { otpSeg = "nomor"; render(); };
  seg.append(a, b);
  wrap.appendChild(seg);
  if (otpSeg === "kode") {
    const otps = data.numbers.filter(n => n.otp);
    if (!otps.length) wrap.appendChild(emptyBox("⏳", "Menunggu kode pertama Anda", "Kode yang masuk ke nomor aktifmu tampil di sini dan bisa disalin kapan saja selama sesi masih aktif.", "", null));
    else for (const n of otps) wrap.appendChild(otpCard(n));
  } else {
    if (!data.numbers.length) wrap.appendChild(emptyBox("📭", "Belum ada nomor aktif", "Ambil nomor dulu lewat tombol + di bawah.", "+ Ambil nomor", () => goTab("take")));
    else for (const n of data.numbers) wrap.appendChild(numberCard(n));
  }
  return wrap;
}

function renderHelp() {
  const wrap = document.createDocumentFragment();
  wrap.appendChild(secHead("❓ Cara pakai"));
  const items = [
    ["📱", "Ambil nomor", "Tekan tombol + lalu pilih layanan dan negara. Nomor langsung diberikan."],
    ["🔑", "Kode OTP", "Kode yang masuk tampil di Beranda dan tab OTP. Tekan Salin untuk menyalin."],
    ["⟳", "Ganti nomor", "Nomor bisa diganti selama belum ada OTP. Tekan Ganti dua kali untuk konfirmasi."],
    ["💬", "Chat bot", "Kode OTP juga dikirim ke chat bot. Sisa waktu sesi ada di bagian atas."],
    ["🎁", "Referral", "Ajak teman lewat link di tab Profil. Lihat jumlah yang sudah dapat OTP di sana."],
  ];
  for (const it of items) {
    const c = el("div", "card");
    c.appendChild(el("div", "help-t", it[0] + "  " + it[1]));
    c.appendChild(el("div", "hint", it[2]));
    wrap.appendChild(c);
  }
  return wrap;
}

function renderProfile() {
  const wrap = document.createDocumentFragment();
  const u = data.user;
  const c1 = el("div", "card");
  c1.appendChild(el("b", "", u.name));
  c1.appendChild(el("div", "hint", "ID " + u.id + (u.username ? ", @" + u.username : "")));
  wrap.appendChild(c1);
  const r = data.referral;
  wrap.appendChild(secHead("🎁 Referral"));
  const stats = el("div", "grid2");
  stats.style.marginTop = "0";
  stats.appendChild(statTile(r.total, "Diajak"));
  stats.appendChild(statTile(r.active, "Sudah dapat OTP"));
  wrap.appendChild(stats);
  const c2 = el("div", "card");
  c2.style.marginTop = "10px";
  c2.appendChild(el("div", "link", r.link));
  const b = el("button", "cta", "Salin link referral");
  b.style.marginTop = "6px";
  b.onclick = () => copy(r.link);
  c2.appendChild(b);
  wrap.appendChild(c2);
  return wrap;
}

function renderTake() {
  const wrap = document.createDocumentFragment();
  if (!catalog) {
    if (catalogState === "failed") { wrap.appendChild(offlineCard(retryCatalog)); return wrap; }
    if (catalogState === "idle") loadCatalogSafe();
    wrap.appendChild(el("div", "card hint", "Memuat daftar layanan…"));
    return wrap;
  }
  if (!catalog.services.length) { wrap.appendChild(el("div", "card hint", "Belum ada layanan yang tersedia.")); return wrap; }
  wrap.appendChild(secHead("➕ Ambil nomor"));
  const chips = el("div", "chips");
  for (const sv of catalog.services) {
    const b = el("button", "chip" + (sv.code === pickedService ? " on" : ""), `${sv.name} (${sv.stock})`);
    b.onclick = () => { pickedService = sv.code; render(); };
    chips.appendChild(b);
  }
  wrap.appendChild(chips);
  const search = el("input", "search");
  search.placeholder = "Cari negara…";
  search.value = countryFilter;
  search.oninput = () => { countryFilter = search.value; document.getElementById("grid").replaceWith(buildGrid()); };
  wrap.appendChild(search);
  wrap.appendChild(el("div", "hint", "Pilih negara, nomor langsung diambil. Kode OTP tetap masuk ke chat bot."));
  wrap.appendChild(buildGrid());
  return wrap;
}

function loadCatalogSafe() {
  if (catalogState === "loading") return;
  catalogState = "loading";
  loadCatalog().then(
    () => { catalogState = "ok"; render(); },
    () => { catalogState = "failed"; render(); }
  );
}
function retryCatalog() { loadCatalogSafe(); render(); }
async function loadCatalog() {
  const r = await fetch(API + "/api/catalog", { headers: { "X-Init-Data": initData } });
  if (!r.ok) throw new Error("catalog " + r.status);
  catalog = await r.json();
  if (!pickedService && catalog.services.length) pickedService = catalog.services[0].code;
}

async function replaceNumber(number) {
  toast("Mengganti nomor…");
  try {
    const r = await fetch(API + "/api/replace", {
      method: "POST",
      headers: { "X-Init-Data": initData, "Content-Type": "application/json" },
      body: JSON.stringify({ number: number }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) { data = j.data; render(); toast("Nomor diganti."); }
    else { toast(j.error || "Gagal mengganti nomor"); }
  } catch (e) {
    toast("Gagal menghubungi server");
  }
}

async function removeNumber(number) {
  toast("Menghapus nomor…");
  try {
    const r = await fetch(API + "/api/remove", {
      method: "POST",
      headers: { "X-Init-Data": initData, "Content-Type": "application/json" },
      body: JSON.stringify({ number: number }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) { data = j.data; render(); toast("Nomor dihapus dari daftar."); }
    else { toast(j.error || "Gagal menghapus nomor"); }
  } catch (e) {
    toast("Gagal menghubungi server");
  }
}

function buildGrid() {
  const grid = el("div", "list");
  grid.id = "grid";
  const q = countryFilter.trim().toLowerCase();
  const list = (catalog.countries[pickedService] || []).filter(c => !q || c.name.toLowerCase().includes(q) || c.code.toLowerCase() === q);
  if (!list.length) grid.appendChild(el("div", "card hint", "Tidak ada negara yang cocok."));
  for (const c of list) {
    const b = el("button", "country");
    b.appendChild(el("span", "fl", c.flag || "🌍"));
    b.appendChild(el("span", "n", c.name));
    b.appendChild(el("span", "s", "stok " + c.stock));
    b.onclick = () => takeNumber(pickedService, c.code);
    grid.appendChild(b);
  }
  return grid;
}

async function takeNumber(service, country) {
  toast("Mengambil nomor…");
  try {
    const r = await fetch(API + "/api/take", {
      method: "POST",
      headers: { "X-Init-Data": initData, "Content-Type": "application/json" },
      body: JSON.stringify({ service: service, country: country }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) {
      data = j.data;
      goTab("home");
      toast("Nomor diambil. Kode OTP akan muncul di chat bot.");
    } else {
      toast(j.error || "Gagal mengambil nomor");
    }
  } catch (e) {
    toast("Gagal menghubungi server");
  }
}

function updateTop() {
  const s = data && data.session;
  setSub(s ? "Sesi aktif, sisa ±" + s.left_min + " menit" : "Tidak ada sesi aktif");
}
function setNav() {
  const ids = { home: "t-home", otp: "t-otp", help: "t-help", prof: "t-prof" };
  for (const k in ids) document.getElementById(ids[k]).classList.toggle("on", tab === k);
}
function goTab(t) { tab = t; render(); window.scrollTo(0, 0); if (!data && t !== "take") load(); }
function render() {
  const view = document.getElementById("view");
  setNav();
  if (tab === "take") { view.replaceChildren(renderTake()); return; }
  if (!data) { view.replaceChildren(el("div", "card hint", "Memuat…")); return; }
  updateTop();
  document.body.classList.toggle("has-otp", (data.numbers || []).some(n => n.otp));
  let f;
  if (tab === "otp") f = renderOtp();
  else if (tab === "help") f = renderHelp();
  else if (tab === "prof") f = renderProfile();
  else f = renderHome();
  view.replaceChildren(f);
}

document.getElementById("t-home").onclick = () => goTab("home");
document.getElementById("t-otp").onclick = () => goTab("otp");
document.getElementById("t-take").onclick = () => goTab("take");
document.getElementById("t-help").onclick = () => goTab("help");
document.getElementById("t-prof").onclick = () => goTab("prof");

// ===== Pemutar musik =====
// Dua jenis lagu:
// 1. File milik Anda sendiri atau berlisensi bebas: { title, artist, src } dengan link langsung ke file .mp3 atau .m4a.
// 2. Lagu Spotify: { title, artist, spotify } dengan ID track dari link Spotify (kode setelah /track/ dan sebelum tanda ?).
//    Lagu Spotify diputar lewat pemutar resmi Spotify. Yang belum login Spotify hanya mendengar cuplikan 30 detik.
const MUSIC_TRACKS = [
  { title: "Lagu Spotify 1", artist: "Spotify", spotify: "1DUXeWnjvSjB2gf0ycWsIa" },
  { title: "Lagu Spotify 2", artist: "Spotify", spotify: "1zu5ZpnrSArdoaT6Qq3yo9" },
];

const music = { idx: 0, audio: new Audio(), loaded: -1 };
music.audio.preload = "none";

function musicEmbed(t) {
  const box = document.getElementById("mu-embed");
  const id = t && t.spotify ? t.spotify : "";
  if (box.dataset.id === id) return;
  box.replaceChildren();
  delete box.dataset.id;
  if (!id) { box.hidden = true; return; }
  const f = document.createElement("iframe");
  f.src = "https://open.spotify.com/embed/track/" + id + "?utm_source=generator&theme=0";
  f.title = "Pemutar Spotify: " + t.title;
  f.allow = "clipboard-write; encrypted-media; fullscreen; picture-in-picture";
  box.appendChild(f);
  box.dataset.id = id;
  box.hidden = false;
}

function musicUi() {
  const t = MUSIC_TRACKS[music.idx];
  const sp = !!(t && t.spotify);
  if (sp && !music.audio.paused) music.audio.pause();
  musicEmbed(t);
  const playing = !music.audio.paused;
  document.getElementById("mu-title").textContent = t ? t.title : "Belum ada lagu";
  document.getElementById("mu-sub").textContent = t ? (t.artist || "") : "Pemilik belum menambahkan lagu";
  const btn = document.getElementById("mu-play");
  btn.hidden = sp;
  btn.textContent = playing ? "⏸" : "▶";
  btn.setAttribute("aria-label", playing ? "Jeda" : "Putar");
  btn.disabled = !t;
  const many = MUSIC_TRACKS.length > 1;
  document.getElementById("mu-prev").disabled = !many;
  document.getElementById("mu-next").disabled = !many;
  document.body.style.paddingBottom = sp ? "290px" : "200px";
}

function musicPlay() {
  const t = MUSIC_TRACKS[music.idx];
  if (!t || t.spotify) return;
  if (music.loaded !== music.idx) { music.audio.src = t.src; music.loaded = music.idx; }
  const p = music.audio.play();
  if (p && p.catch) p.catch(() => toast("Lagu tidak bisa diputar. Coba lagi."));
}

function musicToggle() {
  if (music.audio.paused) musicPlay(); else music.audio.pause();
}

function musicStep(d) {
  if (!MUSIC_TRACKS.length) return;
  const was = !music.audio.paused;
  music.audio.pause();
  music.idx = (music.idx + d + MUSIC_TRACKS.length) % MUSIC_TRACKS.length;
  music.loaded = -1;
  if (was) musicPlay();
  musicUi();
}

music.audio.onplay = musicUi;
music.audio.onpause = musicUi;
music.audio.onended = () => musicStep(1);
music.audio.onerror = () => { if (music.loaded === music.idx) toast("Lagu tidak bisa dimuat."); musicUi(); };
document.getElementById("mu-play").onclick = musicToggle;
document.getElementById("mu-prev").onclick = () => musicStep(-1);
document.getElementById("mu-next").onclick = () => musicStep(1);
musicUi();

load();
setInterval(() => { if (!document.hidden && tab !== "take") load(); }, 20000);
</script>
</body>
</html>
"""


def _handler_class(routes, allowed, bot_token):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # diam: jangan memenuhi log bot
            return

        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            # CORS: halaman boleh dihosting di domain lain. Aman karena login memakai header X-Init-Data, bukan cookie.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "X-Init-Data, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")
            self.end_headers()
            self.wfile.write(data)

        def _api(self, method, path, body):
            key = f"{method} {path}"
            fn = routes.get(key)
            if fn is None:
                return self._send(404, json.dumps({"error": "not_found"}), "application/json")
            raw = self.headers.get("X-Init-Data", "")
            user = verify_init_data(raw, bot_token)
            if not user:
                code = "no_init_data" if not raw else "bad_signature"
                log.warning("Mini App: login ditolak (%s). Periksa BOT_TOKEN dan jam server bila 'bad_signature'.", code)
                return self._send(401, json.dumps({"error": code}), "application/json")
            try:
                uid = int(user["id"])
                if not allowed(uid):
                    return self._send(403, json.dumps({"error": "forbidden"}), "application/json")
                result = fn(user, body)
            except Exception:
                log.exception("Mini App: %s gagal", key)
                return self._send(500, json.dumps({"error": "server"}), "application/json")
            return self._send(200, json.dumps(result, ensure_ascii=False), "application/json; charset=utf-8")

        def do_OPTIONS(self):  # preflight CORS dari browser/Telegram
            return self._send(204, b"", "text/plain; charset=utf-8")

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if path.startswith("/api/"):
                return self._api("GET", path, None)
            return self._send(404, "not found", "text/plain; charset=utf-8")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                return self._send(404, "not found", "text/plain; charset=utf-8")
            try:
                n = min(int(self.headers.get("Content-Length", "0") or 0), 4096)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}
            return self._api("POST", path, body)

    return Handler


def start(port: int, routes: dict, allowed, bot_token: str) -> ThreadingHTTPServer:
    """Jalankan server di thread sendiri.
    routes: {"GET /api/me": fn(user, body), ...}; allowed(uid) -> bool."""
    srv = ThreadingHTTPServer(("0.0.0.0", int(port)), _handler_class(routes, allowed, bot_token))
    threading.Thread(target=srv.serve_forever, daemon=True, name="webapp").start()
    log.info("Mini App berjalan di port %s", port)
    return srv
