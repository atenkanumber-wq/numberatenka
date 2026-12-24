"""Uji ZenexProvider + alur bot terhadap server Zenex palsu (format sesuai dokumentasi v4.0).
Jalankan:  python tests/test_zenex.py
"""
import json
import os
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 18101
os.environ.update(
    PROVIDER="zenex", ZENEX_API_KEY="KEY123", ZENEX_API_BASE=f"http://127.0.0.1:{PORT}",
    ZENEX_WEB_BASE=f"http://127.0.0.1:{PORT}", DB_PATH=":memory:", EDIT_INTERVAL="999",
)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# ----------------------------------------------------------- Zenex palsu
STATE = {"hits": {}, "otps": [], "provisioned": []}


class Z(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self):
        if self.path.startswith("/api/v1/global-broadcast"):
            return True  # feed publik tanpa key
        if self.headers.get("mapikey") != "KEY123":
            self._json(401, {"message": "Invalid API key", "meta": {"code": 401, "status": "error"}})
            return False
        return True

    def do_GET(self):
        STATE["hits"][self.path] = STATE["hits"].get(self.path, 0) + 1
        if not self._auth():
            return
        if self.path == "/v1/active-ranges":
            return self._json(200, {"success": True, "cached": True, "data": {"active_ranges": [
                {"range": "212661XXX", "service": "WhatsApp", "tag": "Premium", "hits": 500},
                {"range": "212662XXX", "service": "WhatsApp", "tag": "Std", "hits": 300},
                {"range": "447384XXX", "service": "WhatsApp", "tag": "Std", "hits": 312},
                {"range": "62812XXX", "service": "WhatsApp", "tag": "Std", "hits": 200},
                {"range": "447384XXX", "service": "Telegram", "tag": "Premium", "hits": 100},
                {"range": "9999XXX", "service": "Telegram", "tag": "Std", "hits": 7},
            ]}})
        if self.path == "/v1/numsuccess/info":
            return self._json(200, {"data": {"otps": list(STATE["otps"])}, "message": "ok",
                                    "meta": {"code": 200, "status": "success"}})
        if self.path.startswith("/api/v1/global-broadcast"):
            now = int(time.time() * 1000)
            return self._json(200, {"success": True, "count": 2, "data": [
                {"id": "a", "number": "447384XXX", "otp": "Your code is 12345", "service": "WHATSAPP",
                 "country": "United Kingdom", "operator": "EE", "time": now - 5000},
                {"id": "b", "number": "212661XXX", "otp": "x", "service": "TELEGRAM",
                 "country": "Morocco", "operator": "IAM", "time": now},
            ]})
        self._json(404, {"message": "not found", "meta": {"code": 404}})

    def do_POST(self):
        STATE["hits"][self.path] = STATE["hits"].get(self.path, 0) + 1
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if not self._auth():
            return
        if self.path == "/v1/getnum":
            prefix = body["range"].upper().split("X")[0]
            num = prefix + "".join(random.choice("0123456789") for _ in range(12 - len(prefix)))
            STATE["provisioned"].append(num)
            return self._json(200, {"data": {"copy": "+" + num, "country": "x", "full_number": num, "iso": "xx",
                                             "number": "+" + num, "operator": "Op", "status": "pending"},
                                    "message": "Virtual number provisioned successfully",
                                    "meta": {"code": 200, "status": "success"}})
        self._json(404, {"message": "not found", "meta": {"code": 404}})


def add_otp(number: str, text: str, idx: int, created="2026-12-04 12:00:00"):
    STATE["otps"].append({"nid": f"ZX_{number[-6:]}_{idx}", "number": number.lstrip("+"), "otp": text,
                          "country": "x", "operator": "y", "created_at": created})


srv = ThreadingHTTPServer(("127.0.0.1", PORT), Z)
threading.Thread(target=srv.serve_forever, daemon=True).start()

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from providers import ProviderError, ZenexProvider, extract_code  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


# ------------------------------------------------------ Telegram stub
class StubTg:
    def __init__(self):
        self.sent, self.edits, self.answers, self.n = [], [], [], 0

    def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))
        return True

    def answer_callback(self, *a, **k):
        self.answers.append(a)

    def send_document(self, *a, **k):
        pass


def buttons(markup):
    return [b for row in markup["inline_keyboard"] for b in row]


# ============================ unit: extract_code
check("kode WhatsApp 123-456", extract_code("Your WhatsApp code 123-456. Don't share") == "123456")
check("kode di awal kalimat", extract_code("849302 is your Instagram code. Don't share it.") == "849302")
check("kode 5 digit", extract_code("Your code is 12345. Do not share.") == "12345")
check("nomor telepon tidak dianggap kode", extract_code("Call +447384561029 code 4455") == "4455")

# ============================ provider
p = ZenexProvider()
svc = p.services()
check("services dari active-ranges (urut stok)", [s.name for s in svc] == ["WHATSAPP", "TELEGRAM"]
      and svc[0].stock == 1312, svc)
p.services(); p.countries("whatsapp")
check("active-ranges di-cache (1 hit)", STATE["hits"]["/v1/active-ranges"] == 1, STATE["hits"])
cs = p.countries("whatsapp")
check("negara: MAROKO(800) > INGGRIS(312) > INDONESIA(200)",
      [(c.code, c.name, c.stock) for c in cs] == [("MA", "MAROKO", 800), ("GB", "INGGRIS", 312), ("ID", "INDONESIA", 200)], cs)
tc = p.countries("telegram")
check("prefix tak dikenal tetap muncul", any(c.name == "+999" for c in tc), tc)

nums = p.acquire("whatsapp", "MA", 5)
check("acquire: 5 nomor unik +212", len(nums) == 5 and len({n.number for n in nums}) == 5
      and all(n.number.startswith("+212") and n.ref == n.number[1:] for n in nums), nums)

config.ZENEX_API_KEY = "SALAH"
try:
    ZenexProvider().services()
    check("API key salah → ProviderError", False)
except ProviderError as e:
    check("API key salah → ProviderError", "Invalid API key" in str(e), e)
config.ZENEX_API_KEY = "KEY123"

# multi-OTP: ambil yang terbaru per nomor, abaikan nomor lain
a, b = nums[0], nums[1]
add_otp(a.number, "Your WhatsApp code 111-222", 0, "2026-12-04 12:00:00")
add_otp(a.number, "999888 is your NEW Resend code", 1, "2026-12-04 12:01:00")
add_otp("+15550001111", "000000 bukan milik kita", 0)
got = p.poll([a.ref, b.ref])
check("poll: resend OTP terbaru menang, nomor lain diabaikan", got == {a.ref: "999888"}, got)

feed = p.live_feed(10)
check("live_feed: urut terbaru, negara & masking", feed and feed[0]["country_iso"] == "MA"
      and feed[1]["country_iso"] == "GB" and feed[1]["number"] == "+447384XXX", feed)

# ============================ bot end-to-end (stub Telegram)
tg = StubTg()
bot = Bot(tg, DB(":memory:"), ZenexProvider())

bot.get_number(1, {"id": 1})
check("Get Number: daftar service dari Zenex", [b["text"] for b in buttons(tg.sent[-1][2]["reply_markup"])] == ["WHATSAPP (1312)", "TELEGRAM (107)"], tg.sent[-1])

bot.on_callback({"id": "c1", "from": {"id": 1}, "data": "c:whatsapp:MA",
                 "message": {"message_id": 50, "chat": {"id": 1}}})
_, txt, kw = tg.edits[-1]
btns = [b["text"] for b in buttons(kw["reply_markup"])]
check("sesi dibuat: 5 nomor MAROKO", "MAROKO 5 Number" in txt and sum(t.startswith("+212") for t in btns) == 5, txt)
s1 = bot.db.active_session_of(1)
n1 = bot.db.active_numbers(s1["id"])

# user ke-2 juga punya sesi → poll harus 1x panggilan untuk semua sesi
bot.on_callback({"id": "c2", "from": {"id": 2}, "data": "c:whatsapp:GB",
                 "message": {"message_id": 51, "chat": {"id": 2}}})
n2 = bot.db.active_numbers(bot.db.active_session_of(2)["id"])

add_otp("+" + n1[0]["ref"], "Your WhatsApp code 123-456", 0)
add_otp("+" + n2[0]["ref"], "654321 is your code", 0)
before = STATE["hits"].get("/v1/numsuccess/info", 0)
bot.watch_once()
check("watcher: 1 panggilan poll untuk 2 sesi", STATE["hits"]["/v1/numsuccess/info"] - before == 1)
_, txt, kw = [e for e in tg.edits if e[0] == 50][-1]  # pesan sesi user 1
check("OTP tampil otomatis (tombol 🔑 123456)", any(b["text"] == "🔑 123456" for b in buttons(kw["reply_markup"])), [b["text"] for b in buttons(kw["reply_markup"])])
check("OTP user ke-2 masuk ke sesinya", bot.db.active_numbers(bot.db.active_session_of(2)["id"])[0]["otp"] == "654321")

# resend OTP → menimpa kode lama
add_otp("+" + n1[0]["ref"], "Your WhatsApp code 777-888", 1, "2030-01-01 00:00:00")
bot.watch_once()
check("resend OTP menimpa kode lama", bot.db.active_numbers(s1["id"])[0]["otp"] == "777888")

# Cek OTP & Live Traffic
bot.check_otp(1, {"id": 1})
check("Cek OTP menampilkan kode", "777888" in tg.sent[-1][1], tg.sent[-1][1])
bot.live_traffic(1, {"id": 1})
config.TRAFFIC_SOURCE = "network"
bot.live_traffic(1, {"id": 1})
check("Live Traffic sumber network (feed Zenex)", "LIVE TRAFFIC" in tg.sent[-1][1] and "MAROKO — 1 SMS" in tg.sent[-1][1], tg.sent[-1][1])
config.TRAFFIC_SOURCE = "bot"

# Zenex error → pesan ramah ke pengguna, bot tidak crash
config.ZENEX_API_KEY = "SALAH"
bot.provider = ZenexProvider()
bot.provider._ranges = []  # paksa ambil ulang
bot.handle({"update_id": 1, "message": {"from": {"id": 1}, "chat": {"id": 1}, "text": "📱 Get Number"}})
check("error Zenex → pesan ⚠️ ke pengguna", tg.sent[-1][1].startswith("⚠️") and "Invalid API key" in tg.sent[-1][1], tg.sent[-1][1])

# ============================ range manual (EXTRA_RANGES)
config.EXTRA_RANGES = config._extra_ranges("whatsapp:62812XXX; whatsapp:49151XXX,whatsapp:5917XXX telegram:62812XXX salah:abc whatsapp:12ab")
check("parse EXTRA_RANGES (yang salah diabaikan)", config.EXTRA_RANGES == [("whatsapp", "62812XXX"), ("whatsapp", "49151XXX"),
      ("whatsapp", "5917XXX"), ("telegram", "62812XXX")], config.EXTRA_RANGES)
config.ZENEX_API_KEY = "KEY123"  # kembalikan (tes sebelumnya memakai key salah)
px = ZenexProvider()
cx = {c.code: c for c in px.countries("whatsapp")}
check("negara manual muncul: Jerman & Bolivia (stok 0), Indonesia tidak ganda",
      {"MA", "GB", "ID", "DE", "BO"} <= set(cx) and cx["DE"].stock == 0 and cx["BO"].stock == 0 and cx["ID"].stock == 200
      and [c.code for c in px.countries("whatsapp")].count("ID") == 1, [(c.code, c.stock) for c in px.countries("whatsapp")])
check("urutan: negara aktif dulu, manual di bawah", [c.code for c in px.countries("whatsapp")][-2:] in (["DE", "BO"], ["BO", "DE"]))
nb = px.acquire("whatsapp", "BO", 3)
check("acquire range manual Bolivia → nomor +591", len(nb) == 3 and all(n.number.startswith("+5917") for n in nb), nb)
nd = px.acquire("whatsapp", "DE", 2)
check("acquire range manual Jerman → nomor +49151", len(nd) == 2 and all(n.number.startswith("+49151") for n in nd), nd)
bx = Bot(StubTg(), DB(":memory:"), px)
_t, mk = bx.countries_view("whatsapp")
labels = [b["text"].split(" ", 1)[-1] for row in mk["inline_keyboard"] for b in row]  # tanpa bendera
check("tombol negara manual tanpa '(0)'", "JERMAN" in labels and "BOLIVIA" in labels and "INDONESIA (200)" in labels, labels)
config.EXTRA_RANGES = []

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
