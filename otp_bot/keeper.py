"""Penjaga bot untuk KiosPanel.

Cara kerja:
- Port publik (yang dibuka KiosPanel untuk Mini App) dibuka oleh file ini dan tidak pernah tertutup.
- bot.py dijalankan sebagai proses anak di port internal (127.0.0.1).
- Permintaan diteruskan ke bot. Kalau bot mati atau sedang restart, Mini App menampilkan
  halaman "Bot sedang offline" dari file ini, bukan halaman 503 KiosPanel.
- Bot dijalankan ulang otomatis. Jeda awal 5 detik, naik sampai 60 detik kalau bot terus mati.
- Setiap kali bot mati sendiri, penjaga mencatat sebabnya (kode keluar, 60 baris log terakhir, memori terakhir)
  ke file crash-log.txt dan memberi tahu owner lewat Telegram. Perintah /crash di bot menampilkan catatan terakhir.
- Bot yang masih hidup tapi macet (tidak ada denyut aktivitas selama KEEPER_STALL_SECONDS) dimatikan paksa dan dijalankan ulang.

Pemakaian: tidak perlu diubah. Perintah start yang sudah ada (menjalankan bot.py) tetap dipakai.
bot.py sendiri memanggil file ini kalau tidak dijalankan sebagai proses anak.
"""
import html
import http.client
import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque

BASE = os.path.dirname(os.path.abspath(__file__))
PUBLIC_PORT = int(os.getenv("PORT") or os.getenv("SERVER_PORT") or "10071")
INTERNAL_PORT = int(os.getenv("KEEPER_INTERNAL_PORT") or PUBLIC_PORT + 7000)
BOT_CMD = [sys.executable, os.path.join(BASE, "bot.py")]
# Direktori kerja asli saat bot dijalankan (sebelum apa pun berpindah). Bot anak harus memakai
# direktori ini, bukan folder bot, supaya DB_PATH (relatif) tetap menunjuk ke file database yang sama.
ENTRY_CWD = os.getcwd()

sys.path.insert(0, BASE)
import webapp  # noqa: E402  (halaman Mini App yang sama dengan yang dipakai bot)

OFFLINE_PAGE = webapp.PAGE.encode("utf-8")
SKIP_REQ = {"host", "connection", "keep-alive", "transfer-encoding", "content-length"}
SKIP_RESP = {"connection", "keep-alive", "transfer-encoding", "content-length", "server", "date"}
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "X-Init-Data, Content-Type",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Max-Age": "600",
}

# ---- pemantauan kematian / macet
CRASH_LOG = os.getenv("KEEPER_CRASH_LOG") or os.path.join(ENTRY_CWD, "crash-log.txt")
CRASH_LOG_MAX = 256 * 1024                       # ukuran maksimum file catatan; bagian lama dipotong
HB_DIR = os.getenv("KEEPER_HEARTBEAT_DIR") or ENTRY_CWD
HB_FILES = ("hb_poll", "hb_watch")               # denyut dari loop Telegram dan loop pemantau di bot.py
TAIL_LINES = 60
NOTIFY = os.getenv("KEEPER_NOTIFY", "1") == "1"
NOTIFY_MIN_GAP = float(os.getenv("KEEPER_NOTIFY_MIN_GAP", "600"))   # jarak minimal antar pesan peringatan ke owner
STALL_SECONDS = float(os.getenv("KEEPER_STALL_SECONDS", "900"))     # tanpa denyut selama ini = macet (0 = pemeriksaan macet mati)
STALL_GRACE = float(os.getenv("KEEPER_STALL_GRACE", "900"))         # waktu start yang tidak diperiksa (iVAS bisa lambat memuat)
POLL_SECONDS = float(os.getenv("KEEPER_POLL_SECONDS", "10"))                 # jarak pemeriksaan macet/memori
RECOVER_AFTER = float(os.getenv("KEEPER_RECOVER_AFTER", "90"))      # bot dianggap pulih setelah hidup sekian detik

stopping = threading.Event()
child = None  # proses bot.py yang sedang berjalan


def log(fmt, *args):
    text = fmt % args if args else fmt
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "[keeper]", text, flush=True)


def _env(name, default=""):
    """Baca variabel dari lingkungan, atau dari file .env (penjaga berjalan sebelum config bot dimuat)."""
    v = os.environ.get(name)
    if v:
        return v
    for d in (ENTRY_CWD, BASE, os.path.dirname(BASE)):
        try:
            with open(os.path.join(d, ".env"), encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    if key.strip() == name:
                        return val.strip().strip("\"'")
        except OSError:
            continue
    return default


def _owner_ids():
    return [int(x) for x in (_env("OWNER_ID", "9091742194") or "").replace(" ", "").split(",") if x.isdigit()]


def tg_send(text):
    """Kirim pesan ke owner langsung lewat Bot API (bot.py sendiri sedang mati/macet, jadi tidak bisa dipakai)."""
    token = _env("BOT_TOKEN")
    if not (NOTIFY and token):
        return False
    base = (_env("TELEGRAM_API_BASE") or "https://api.telegram.org").rstrip("/")
    ok = False
    for oid in _owner_ids():
        try:
            data = urllib.parse.urlencode({"chat_id": oid, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}).encode()
            urllib.request.urlopen(urllib.request.Request(f"{base}/bot{token}/sendMessage", data=data), timeout=15).read()
            ok = True
        except Exception as e:
            log("pesan ke owner %s gagal: %s", oid, e)
    return ok


_notify_state = {"last": 0.0, "skipped": 0}


def notify(text, force=False):
    """Kirim peringatan ke owner di thread terpisah (tidak menunda restart). Peringatan beruntun digabung agar tidak membanjiri."""
    now = time.time()
    if not force and now - _notify_state["last"] < NOTIFY_MIN_GAP:
        _notify_state["skipped"] += 1
        return False
    extra = ""
    if _notify_state["skipped"]:
        extra = f"\n\n<i>(+{_notify_state['skipped']} kejadian lain sejak pesan sebelumnya)</i>"
        _notify_state["skipped"] = 0
    _notify_state["last"] = now
    threading.Thread(target=tg_send, args=(text + extra,), daemon=True, name="notify").start()
    return True


EXIT_HINTS = {
    -9: "dimatikan paksa oleh sistem (biasanya kehabisan RAM)",
    -15: "dihentikan (SIGTERM)",
    -11: "crash fatal di tingkat sistem (segfault)",
    137: "dimatikan paksa oleh sistem (biasanya kehabisan RAM)",
    1: "program berhenti karena error",
    0: "program selesai sendiri (tidak seharusnya berhenti)",
}


def last_error(tail) -> str:
    """Baris yang paling menjelaskan sebab berhenti: baris terakhir dari traceback, atau baris log terakhir."""
    lines = [x.strip() for x in tail if x.strip()]
    for x in reversed(lines):
        head = x.split(":", 1)[0]
        if head.endswith(("Error", "Exception", "Exit", "Interrupt")) or x.startswith("SystemExit"):
            return x[:300]
    return (lines[-1] if lines else "(tidak ada keluaran)")[:300]


def fmt_age(sec) -> str:
    sec = int(sec)
    if sec < 120:
        return f"{sec} detik"
    if sec < 7200:
        return f"{sec // 60} menit"
    return f"{sec // 3600} jam {sec % 3600 // 60} menit"


def rss_mb(pid):
    """Memori (MB) proses di Linux, atau None."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def write_crash_log(kind, code, lived, tail, rss, reason=""):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    head = f"=== {stamp} | {kind} | kode {code} | hidup {fmt_age(lived)}" + (f" | memori terakhir {rss} MB" if rss else "") + "\n"
    if reason:
        head += f"Sebab: {reason}\n"
    block = head + "\n".join(tail) + "\n\n"
    try:
        old = ""
        if os.path.exists(CRASH_LOG):
            with open(CRASH_LOG, encoding="utf-8", errors="replace") as f:
                old = f.read()
        data = old + block
        if len(data) > CRASH_LOG_MAX:
            cut = data.find("=== ", len(data) - CRASH_LOG_MAX)
            data = data[cut:] if cut >= 0 else data[-CRASH_LOG_MAX:]
        with open(CRASH_LOG, "w", encoding="utf-8") as f:
            f.write(data)
    except OSError as e:
        log("gagal menulis %s: %s", CRASH_LOG, e)


def stalled_beat(started, now=None):
    """Nama denyut yang berhenti terlalu lama (atau None). Denyut yang belum pernah muncul dihitung sejak bot dimulai."""
    now = now or time.time()
    if STALL_SECONDS <= 0 or now - started < STALL_GRACE:
        return None
    for name in HB_FILES:
        try:
            t = os.path.getmtime(os.path.join(HB_DIR, name))
        except OSError:
            t = started
        if now - max(t, started) > STALL_SECONDS:
            return name
    return None


def _pump(proc, tail):
    """Teruskan keluaran bot ke konsol seperti biasa, sambil menyimpan 60 baris terakhir."""
    try:
        for line in iter(proc.stdout.readline, ""):
            line = line.rstrip("\n")
            tail.append(line)
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
    except (ValueError, OSError):
        pass


def _die_with_parent():
    """Linux: bot anak ikut berhenti kalau penjaga berhenti (termasuk di-kill paksa)."""
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG = 1
    except Exception:
        pass


def run_once(started_log=True):
    """Jalankan bot.py sekali sampai berhenti. Mengembalikan (kode, lama_hidup, tail, rss_mb, alasan_macet, pernah_pulih)."""
    global child
    env = dict(os.environ)
    env["PORT"] = str(INTERNAL_PORT)   # webapp bot memakai PORT (lihat bot.py)
    env.pop("SERVER_PORT", None)
    env["KEEPER_CHILD"] = "1"          # bot.py tahu ini proses anak, jadi tidak memanggil penjaga lagi
    env["KEEPER_HEARTBEAT_DIR"] = HB_DIR
    env["PYTHONUNBUFFERED"] = "1"
    for name in HB_FILES:              # buang denyut lama dari proses sebelumnya
        try:
            os.remove(os.path.join(HB_DIR, name))
        except OSError:
            pass
    started = time.time()
    log("menjalankan bot.py (port internal %s)", INTERNAL_PORT)
    preexec = _die_with_parent if sys.platform.startswith("linux") else None
    child = subprocess.Popen(BOT_CMD, cwd=ENTRY_CWD, env=env, preexec_fn=preexec, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
    tail = deque(maxlen=TAIL_LINES)
    pump = threading.Thread(target=_pump, args=(child, tail), daemon=True, name="pump")
    pump.start()
    rss, stall, recovered = None, None, False
    code = None
    while code is None:
        try:
            code = child.wait(timeout=POLL_SECONDS)
            break
        except subprocess.TimeoutExpired:
            pass
        m = rss_mb(child.pid)
        rss = m if m is not None else rss
        if not recovered and time.time() - started >= RECOVER_AFTER:
            recovered = True
            if _pending["crashed"]:
                _pending["crashed"] = False
                notify("✅ <b>Bot hidup lagi</b> dan berjalan normal.", force=True)
        stall = stalled_beat(started)
        if stall:
            log("bot macet: denyut %s berhenti lebih dari %s detik. Dimatikan paksa", stall, int(STALL_SECONDS))
            child.terminate()
            try:
                code = child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                code = child.wait()
            break
    lived = time.time() - started
    pump.join(timeout=2)
    child = None
    return code, lived, list(tail), rss, stall, recovered


_pending = {"crashed": False}


def supervise():
    """Jalankan bot.py, dan jalankan ulang kalau berhenti."""
    backoff = 5
    while not stopping.is_set():
        code, lived, tail, rss, stall, _rec = run_once()
        if stopping.is_set():
            break
        if lived > 120:
            backoff = 5
        if stall:
            reason = f"macet: denyut '{stall}' berhenti lebih dari {fmt_age(STALL_SECONDS)}"
            write_crash_log("MACET", code, lived, tail, rss, reason)
            msg = (f"🧊 <b>Bot macet</b> dan dimulai ulang paksa.\nLoop <code>{html.escape(stall)}</code> tidak bergerak selama "
                   f"{fmt_age(STALL_SECONDS)}.\nHidup sebelumnya: {fmt_age(lived)}.")
        else:
            reason = f"{EXIT_HINTS.get(code, 'berhenti')} ({last_error(tail)})"
            write_crash_log("MATI", code, lived, tail, rss, reason)
            msg = (f"⚠️ <b>Bot berhenti sendiri</b>\nKode keluar: <code>{code}</code> — {html.escape(EXIT_HINTS.get(code, 'berhenti'))}\n"
                   f"Hidup selama: {fmt_age(lived)}\nBaris terakhir: <code>{html.escape(last_error(tail)[:200])}</code>")
            if rss:
                msg += f"\nMemori terakhir terpantau: {rss} MB"
        _pending["crashed"] = True
        msg += f"\n\nDimulai ulang dalam {backoff} detik. Detail: /crash"
        notify(msg)
        log("bot berhenti (kode %s). Mini App memakai halaman offline. Coba lagi dalam %s detik", code, backoff)
        stopping.wait(backoff)
        backoff = min(backoff * 2, 60)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "keeper"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    def do_OPTIONS(self):
        self._proxy("OPTIONS")

    def _proxy(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in SKIP_REQ}
        try:
            conn = http.client.HTTPConnection("127.0.0.1", INTERNAL_PORT, timeout=20)
            conn.request(method, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
            out = [(k, v) for k, v in resp.getheaders() if k.lower() not in SKIP_RESP]
            conn.close()
        except (OSError, http.client.HTTPException):
            return self._offline(method)
        self.send_response(status)
        for k, v in out:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _offline(self, method):
        path = self.path.split("?", 1)[0]
        if method == "OPTIONS":
            return self._send(204, b"", "text/plain; charset=utf-8")
        if path.startswith("/api/"):
            body = json.dumps({"error": "offline"}).encode("utf-8")
            return self._send(503, body, "application/json; charset=utf-8")
        if method == "GET" and path in ("/", "/index.html"):
            return self._send(200, OFFLINE_PAGE, "text/html; charset=utf-8")
        return self._send(404, b"not found", "text/plain; charset=utf-8")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in CORS.items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)


def on_signal(signum, frame):
    log("sinyal %s diterima, menghentikan bot", signum)
    stopping.set()
    proc = child
    if proc is not None and proc.poll() is None:
        proc.terminate()


def main():
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", PUBLIC_PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sup = threading.Thread(target=supervise, daemon=True)
    sup.start()
    log("port publik %s, bot di port internal %s", PUBLIC_PORT, INTERNAL_PORT)
    while not stopping.is_set():
        time.sleep(1)
    sup.join(timeout=15)
    proc = child
    if proc is not None and proc.poll() is None:
        proc.kill()
    srv.shutdown()
    log("selesai")


if __name__ == "__main__":
    main()
