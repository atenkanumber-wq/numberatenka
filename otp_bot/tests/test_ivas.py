"""Uji provider iVAS (server iVAS palsu) + CompositeProvider + integrasi bot. Jalankan: python tests/test_ivas.py"""
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

os.environ.update(PROVIDER="mock", DB_PATH=":memory:", POLL_INTERVAL="0.1", EDIT_INTERVAL="999", MOCK_OTP_DELAY="9999")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from ivas import IvasProvider  # noqa: E402
from providers import CompositeProvider, MockProvider, ProviderError  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


# ---------------- iVAS palsu ----------------
S = {"numbers": [], "messages": [], "log": [], "mode": "ok", "key": "sk_live_TEST"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        S["log"].append((u.path, q))
        if self.headers.get("Authorization") != f"Bearer {S['key']}":
            return self._send(401, {"success": False, "error": {"code": "UNAUTHORIZED", "message": "bad key"}})
        if S["mode"] == "429":
            return self._send(429, {"success": False, "error": {"code": "RATE_LIMIT_EXCEEDED"}}, {"Retry-After": "1"})
        if u.path.endswith("/numbers"):
            per, page = int(q.get("per_page", 20)), int(q.get("page", 1))
            rows = S["numbers"][(page - 1) * per: page * per]
            return self._send(200, {"success": True, "data": rows,
                                    "pagination": {"current_page": page, "per_page": per, "total": len(S["numbers"])}})
        if u.path.endswith("/messages"):
            return self._send(200, {"success": True, "data": S["messages"]})
        self._send(404, {"success": False, "error": {"code": "NOT_FOUND"}})


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
config.IVAS_API_KEY = "sk_live_TEST"
config.IVAS_API_BASE = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
config.IVAS_MIN_GAP = 0          # uji tanpa jeda (produksi minimal 6.5 dtk)
config.IVAS_POLL_MIN = 0
config.IVAS_REUSE_COOLDOWN = 900


def iso_now(delta=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).isoformat(timespec="seconds")


S["numbers"] = (
    [{"number": f"62883453998{i:02d}", "range_name": "INDONESIA 36859", "a2p_rate": 0.012} for i in range(100)]
    + [{"number": f"4915112345{i:02d}", "range_name": "GERMANY 1", "a2p_rate": 0.012} for i in range(60)]
    + [{"number": f"59171234{i:03d}", "range_name": "BOLIVIA 7", "a2p_rate": 0.012} for i in range(5)]
)

# 1) daftar nomor + paginasi (165 nomor = 2 halaman) + stok per negara
iv = IvasProvider(autostart=False)
iv.refresh_numbers()
check("paginasi: 165 nomor terbaca dari 2 halaman", len(iv._pool) == 165 and [l[1].get("page") for l in S["log"] if l[0].endswith("/numbers")] == ["1", "2"], (len(iv._pool), S["log"]))
cs = {c.code: c.stock for c in iv.countries("whatsapp")}
check("stok per negara dari awalan nomor (ID 100, DE 60, BO 5)", cs == {"ID": 100, "DE": 60, "BO": 5}, cs)
check("layanan lain tidak menampilkan stok iVAS", iv.countries("telegram") == [])
check("service whatsapp stok total 165", [(s.code, s.stock) for s in iv.services()] == [("whatsapp", 165)])

# 2) acquire: unik, ref berstempel waktu, terkunci walau DB belum menyimpan
a = iv.acquire("whatsapp", "BO", 3)
b = iv.acquire("whatsapp", "BO", 3)
digs = [n.number for n in a + b]
check("acquire: 5 nomor Bolivia habis dibagi, tanpa duplikat (3 + 2)", len(a) == 3 and len(b) == 2 and len(set(digs)) == 5, digs)
check("nomor berformat +kode dan ref iv:<digit>@<waktu>", a[0].number.startswith("+591") and a[0].ref.startswith("iv:591") and "@" in a[0].ref, a[0])
try:
    iv.acquire("whatsapp", "BO", 1)
    check("stok habis → ProviderError", False)
except ProviderError as e:
    check("stok habis → ProviderError", "habis" in str(e), e)
check("stok Bolivia tampil 0 → negara hilang dari daftar", "BO" not in {c.code for c in iv.countries("whatsapp")})

# 3) poll: SMS sebelum nomor diambil diabaikan; terbaru menang; kode diekstrak
iv2 = IvasProvider(autostart=False)
iv2.refresh_numbers()
n1, n2, n3 = iv2.acquire("whatsapp", "DE", 3)
d1, d2, d3 = (n.number.lstrip("+") for n in (n1, n2, n3))
S["messages"] = [  # terbaru dulu
    {"source": "WhatsApp", "number": d1, "message": "Your WhatsApp code: 482-913", "received_at": iso_now(+1)},
    {"source": "WhatsApp", "number": d1, "message": "Your WhatsApp code: 111-111", "received_at": iso_now(-0)},
    {"source": "Google", "number": d2, "message": "G-777000 is your Google verification code", "received_at": iso_now(-3600)},  # lama
    {"source": "x", "number": "99999999999", "message": "bukan nomor kita 123456", "received_at": iso_now(+2)},
]
got = iv2.poll([n1.ref, n2.ref, n3.ref])
check("poll: kode WhatsApp 482-913 → 482913 (yang terbaru)", got.get(n1.ref) == "482913", got)
check("poll: SMS 1 jam sebelum nomor diambil diabaikan (milik pengguna lama)", n2.ref not in got, got)
check("poll: nomor tanpa SMS tidak muncul", n3.ref not in got)
check("sms_text menyimpan isi SMS", "WhatsApp code" in iv2.sms_text(n1.ref))
check("ref asing (Zenex) diabaikan, tidak error", iv2.poll(["6281234567890"]) == {})

# 4) kesalahan: key salah, 429 → pakai data lama / diblok
S["key"] = "lain"
try:
    IvasProvider(autostart=False).refresh_numbers()
    check("key salah → pesan jelas", False)
except ProviderError as e:
    check("key salah → pesan jelas", "API key" in str(e), e)
S["key"] = "sk_live_TEST"
S["mode"] = "429"
before = len(S["log"])
try:
    iv2._msgs_at = 0
    got = iv2.poll([n1.ref])
    check("429 → pakai SMS terakhir (cache), tidak crash", got.get(n1.ref) == "482913", got)
except ProviderError as e:
    check("429 → pakai SMS terakhir (cache), tidak crash", False, e)
iv2._msgs_at = 0
n_req = len(S["log"])
iv2.poll([n1.ref])
check("setelah 429 tidak menembak API lagi selama Retry-After", len(S["log"]) == n_req, (n_req, len(S["log"])))
S["mode"] = "ok"

# 5) DB: nomor terpakai & masa pendinginan
db = DB(":memory:")
iv3 = IvasProvider(autostart=False)
iv3.attach_db(db)
iv3.refresh_numbers()
sid = db.create_session(1, 1, "whatsapp", "BO", 30)
pick = iv3.acquire("whatsapp", "BO", 5)
db.add_numbers(sid, [(n.number, n.ref) for n in pick])
iv3._reserved.clear()   # simulasi: reservasi sudah lewat, yang menahan hanya DB
check("sesi aktif menahan nomor (BO habis)", "BO" not in {c.code for c in iv3.countries("whatsapp")})
db.close_session(sid)
check("sesi baru ditutup → masih masa pendinginan (BO belum kembali)", "BO" not in {c.code for c in iv3.countries("whatsapp")})
config.IVAS_REUSE_COOLDOWN = 0
check("setelah pendinginan lewat → BO bebas lagi (5)", {c.code: c.stock for c in iv3.countries("whatsapp")}.get("BO") == 5)
config.IVAS_REUSE_COOLDOWN = 900

# 6) Composite: gabung katalog, prioritas iVAS, rute OTP, satu provider error tidak fatal
mock = MockProvider()
comp = CompositeProvider([iv3, mock])
codes = {c.code: c.stock for c in comp.countries("whatsapp")}
check("katalog gabungan: ID = stok iVAS (100) + Mock (9320)", codes.get("ID") == 100 + 9320 and "DE" in codes and "MA" in codes, codes)
nums = comp.acquire("whatsapp", "ID", 5)
check("prioritas: iVAS dulu (5 nomor semua iv:)", all(n.ref.startswith("iv:") for n in nums), nums)
iv3._reserved.clear()
cs_de = {c.code: c.stock for c in iv3.countries("whatsapp")}
only_mock = comp.acquire("whatsapp", "MA", 2)
check("negara hanya di Mock → diambil dari Mock (ref tanpa awalan)", len(only_mock) == 2 and not only_mock[0].ref.startswith("iv:"))
mixed_refs = [nums[0].ref, only_mock[0].ref]
d0 = nums[0].number.lstrip("+")
S["messages"] = [{"source": "W", "number": d0, "message": "code 556677 here", "received_at": iso_now(+1)}]
got = comp.poll(mixed_refs)
check("poll dirutekan ke iVAS untuk ref iv:, Mock untuk lainnya", got.get(nums[0].ref) == "556677", got)
check("sms_text dirutekan ke provider asal", "556677" in comp.sms_text(nums[0].ref))


class Boom(MockProvider):
    def countries(self, service):
        raise ProviderError("api mati")

    def poll(self, refs):
        raise ProviderError("api mati")


comp2 = CompositeProvider([iv3, Boom()])
check("satu provider error → katalog dari provider lain tetap tampil", any(c.code == "DE" for c in comp2.countries("whatsapp")))
check("poll: satu provider error tetap mengembalikan OTP provider sehat", comp2.poll([nums[0].ref, "+212600000000"]).get(nums[0].ref) == "556677")
try:
    CompositeProvider([Boom()]).poll(["+1"])
    check("semua provider error → ProviderError", False)
except ProviderError:
    check("semua provider error → ProviderError", True)


# 7) Integrasi bot: sesi Get Number & Get File dari stok iVAS
class StubTg:
    def __init__(self):
        self.sent, self.edits, self.docs, self.n = [], [], [], 0

    def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))

    def send_document(self, chat_id, name, data, caption=""):
        self.docs.append((name, data.decode(), caption))

    def answer_callback(self, *a, **k):
        pass


config.IVAS_REUSE_COOLDOWN = 900
ivb = IvasProvider(autostart=False)
ivb.refresh_numbers()
tg, db2 = StubTg(), DB(":memory:")
bot = Bot(tg, db2, CompositeProvider([ivb, MockProvider()]))
check("Bot memasang DB ke provider (attach_db)", ivb._busy_src == db2.busy_numbers)
config.NUMBERS_PER_REQUEST = 3
bot.start_session(7, 7, "whatsapp", "DE")
s = db2.active_session_of(7)
nn = db2.active_numbers(s["id"])
check("Get Number: 3 nomor Jerman dari iVAS tersimpan di sesi", len(nn) == 3 and all(n["ref"].startswith("iv:4915") for n in nn), [dict(n) for n in nn])
S["messages"] = [{"source": "W", "number": nn[0]["number"].lstrip("+"), "message": "WhatsApp code 246-810", "received_at": iso_now(+1)}]
bot.watch_once()
nn = db2.active_numbers(s["id"])
check("watcher: OTP iVAS masuk ke sesi", nn[0]["otp"] == "246810" and nn[1]["otp"] is None, [dict(n) for n in nn])
live = ivb.countries("whatsapp")
de_free = next(c.stock for c in live if c.code == "DE")
check("stok Jerman berkurang 3 saat sesi aktif (60 → 57)", de_free == 57, de_free)
bot.end_session(db2.get_session(s["id"]), "closed", "selesai", edit=False)
check("sesi ditutup → nomor masih dikunci masa pendinginan (stok tetap 57)", next(c.stock for c in ivb.countries("whatsapp") if c.code == "DE") == 57)
config.FILE_NUMBERS_PER_FILE = 20
cq = {"id": "x"}
bot._make_file(7, {"id": 7}, "whatsapp", "ID")
check("Get File: berkas berisi 20 nomor Indonesia dari iVAS", tg.docs and len(tg.docs[-1][1].split()) == 20 and tg.docs[-1][1].split()[0].startswith("+62883"), tg.docs[-1:] )
check("Get File: paket iVAS tampil di daftar paket (ID, stok gabungan)", any(c.code == "ID" for _st, _sv, c in bot.top_packages(10)))
check("stok negara hanya-iVAS (Bolivia) tampil di daftar negara", any(c.code == "BO" for c in bot.provider.countries("whatsapp")))

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
