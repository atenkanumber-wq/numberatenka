"""Uji end-to-end bot terhadap server Telegram palsu."""
import json, os, sys, threading, time, queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 18099
os.environ.update(
    BOT_TOKEN="123:TEST", TELEGRAM_API_BASE=f"http://127.0.0.1:{PORT}", PROVIDER="mock",
    POLL_INTERVAL="0.5", EDIT_INTERVAL="2", MOCK_OTP_DELAY="0.5", SESSION_MINUTES="0.35",  # ~21 detik
    DB_PATH=":memory:", OTP_GROUP_URL="https://t.me/example_otp",
)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

updates, calls, msgs = queue.Queue(), [], {}
lock = threading.Lock()
counter = [100]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        ctype = self.headers.get("Content-Type", "")
        body = json.loads(raw) if "json" in ctype else {"_multipart": True, "raw": raw[:3000].decode("latin1")}
        res = None
        if method == "getUpdates":
            out = []
            try:
                out.append(updates.get(timeout=1))
                while not updates.empty():
                    out.append(updates.get_nowait())
            except queue.Empty:
                pass
            res = out
        else:
            with lock:
                calls.append((method, body))
                if method == "sendMessage":
                    counter[0] += 1
                    msgs[counter[0]] = body
                    res = {"message_id": counter[0], "chat": {"id": body["chat_id"]}}
                elif method == "editMessageText":
                    old = msgs.get(body["message_id"])
                    same = old and old["text"] == body["text"] and old.get("reply_markup") == body.get("reply_markup")
                    if same:
                        return self._send({"ok": False, "error_code": 400, "description": "Bad Request: message is not modified"})
                    msgs[body["message_id"]] = body
                    res = {"message_id": body["message_id"]}
                else:
                    res = True
        self._send({"ok": True, "result": res})

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

import config
from bot import Bot
from db import DB
from providers import make_provider
from tgapi import Tg

bot = Bot(Tg(config.BOT_TOKEN, config.TELEGRAM_API_BASE), DB(config.DB_PATH), make_provider())
threading.Thread(target=bot.run, daemon=True).start()

USER = {"id": 7, "first_name": "Budi"}
CHAT = {"id": 7}
uid = [0]


def say(text):
    uid[0] += 1
    updates.put({"update_id": uid[0], "message": {"from": USER, "chat": CHAT, "text": text}})


def tap(mid, data):
    uid[0] += 1
    updates.put({"update_id": uid[0], "callback_query": {"id": f"cb{uid[0]}", "from": USER, "data": data,
                                                          "message": {"message_id": mid, "chat": CHAT}}})


def last(method, since=0):
    with lock:
        c = [x for x in calls[since:] if x[0] == method]
    return c[-1][1] if c else None


def kb_texts(body):
    return [[b["text"] for b in row] for row in body["reply_markup"]["inline_keyboard"]]


fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
    if not cond:
        fails.append(name)


# 1 /start
say("/start"); time.sleep(1)
b = last("sendMessage")
check("/start kirim reply keyboard 4 tombol", b and len(b["reply_markup"]["keyboard"]) == 2 and "Get Number" in b["reply_markup"]["keyboard"][0][0]["text"])
check("tombol bergaya warna", b["reply_markup"]["keyboard"][0][0].get("style") == "success")

# 2 Get Number -> service list
say("📱 Get Number"); time.sleep(1)
b = last("sendMessage")
check("Pilih Service tampil", "Pilih Service" in b["text"] and "WHATSAPP" in kb_texts(b)[0][0], b["text"])
mid_menu = max(msgs)

# 3 pilih service -> negara
tap(mid_menu, "s:whatsapp"); time.sleep(1)
b = msgs[mid_menu]
t = kb_texts(b)
check("Pilih Negara — WHATSAPP", "Pilih Negara — WHATSAPP" in b["text"], b["text"])
check("negara teratas MAROKO (kiri-atas, ada bendera) + Cari Negara + Kembali", "MAROKO" in t[0][0] and len(t[0]) == 2 and t[-2] == ["Cari Negara"] and t[-1] == ["Kembali"], t)

# Kembali
tap(mid_menu, "bk"); time.sleep(0.7)
check("Kembali -> daftar service", "Pilih Service" in msgs[mid_menu]["text"])
tap(mid_menu, "s:whatsapp"); time.sleep(0.7)

# 4 pilih MAROKO
tap(mid_menu, "c:whatsapp:MA"); time.sleep(1)
b = msgs[mid_menu]
t = kb_texts(b)
check("sesi: header MAROKO 5 Number", "MAROKO 5 Number" in b["text"] and "Menunggu OTP masuk" in b["text"] and "Last sync" in b["text"], b["text"])
nums = [r[0] for r in t[:5]]
check("5 nomor +212", len(nums) == 5 and all(n.startswith("+212") and len(n) == 13 for n in nums), nums)
check("SALIN ALL NUMBER + Change + Link Group", t[5] == ["SALIN ALL NUMBER"] and t[6] == ["Change Number", "Change Country"] and t[7] == ["🚫 Nomor bermasalah"] and t[8] == ["Link Group"], t)
ib = b["reply_markup"]["inline_keyboard"]
check("copy_text nomor & salin semua", ib[0][0]["copy_text"]["text"] == nums[0] and ib[5][0]["copy_text"]["text"] == "\n".join(nums))
check("Link Group url", ib[8][0]["url"] == "https://t.me/example_otp")
first_numbers = nums

# 5 OTP muncul lewat watcher
time.sleep(4)
b = msgs[mid_menu]
check("OTP muncul via edit otomatis", "OTP masuk" in b["text"] and any(len(r) == 2 and r[1]["text"].startswith("🔑") for r in b["reply_markup"]["inline_keyboard"][:5]), b["text"])

# 6 Cek OTP, Live Traffic, Get File
say("🔍 Cek OTP"); time.sleep(1)
check("Cek OTP", "OTP masuk" in last("sendMessage")["text"] and "<code>" in last("sendMessage")["text"], last("sendMessage")["text"])
say("🚦 Live Traffic"); time.sleep(1)
t_lt = last("sendMessage")["text"]
check("Live Traffic: peringkat negara + persen", "LIVE TRAFFIC" in t_lt and "MAROKO" in t_lt and "SMS (" in t_lt and "%" in t_lt, t_lt)
say("📁 Get File"); time.sleep(1)
b = last("sendMessage")
check("Get File menampilkan tabel paket + tombol", "DOWNLOAD FILE NOMOR" in b["text"] and "<pre>" in b["text"] and "Back Menu" in str(b["reply_markup"]), b["text"])
tap(max(msgs), "fh"); time.sleep(1)
d = last("sendDocument")
check("Riwayat 24 jam dikirim sebagai dokumen", d is not None and "riwayat_" in d["raw"] and "+212" in d["raw"], d)

# 7 Change Number
sid = bot.db.active_session_of(7)["id"]
tap(mid_menu, f"cn:{sid}"); time.sleep(1.2)
b = msgs[mid_menu]
new_nums = [r[0] for r in kb_texts(b)[:5]]
check("Change Number: nomor baru, pesan sama", new_nums != first_numbers and "MAROKO 5 Number" in b["text"], new_nums)
check("sesi lama ditutup, hanya 1 aktif", len(bot.db.active_sessions()) == 1)

# 8 Change Country -> cari negara
sid = bot.db.active_session_of(7)["id"]
tap(mid_menu, f"cc:{sid}"); time.sleep(0.8)
check("Change Country -> daftar negara", "Pilih Negara" in msgs[mid_menu]["text"])
tap(mid_menu, "f:whatsapp"); time.sleep(0.5)
say("indo"); time.sleep(1)
b = last("sendMessage")
check("Cari Negara 'indo' -> INDONESIA", "INDONESIA" in kb_texts(b)[0][0], b)
tap(max(msgs), "c:whatsapp:ID"); time.sleep(1)
tgt = max(msgs)
check("pilih INDONESIA dari hasil cari -> sesi", any("INDONESIA 5 Number" in m["text"] for m in msgs.values()))

# 9 Sesi lain tidak bisa dikontrol
USER2 = {"id": 8, "first_name": "X"}
uid[0] += 1
updates.put({"update_id": uid[0], "callback_query": {"id": "cbX", "from": USER2, "data": f"cn:{bot.db.active_session_of(7)['id']}",
                                                      "message": {"message_id": 1, "chat": {"id": 8}}}})
time.sleep(1)
ans = last("answerCallbackQuery")
check("user lain ditolak mengontrol sesi", ans and "Bukan sesi Anda" in ans.get("text", ""), ans)

# 10 Expiry
time.sleep(24)
check("sesi kedaluwarsa otomatis", len(bot.db.active_sessions()) == 0)
ended = [m for m in msgs.values() if "sesi berakhir" in m["text"]]
check("pesan diedit jadi 'sesi berakhir' + tanpa tombol", bool(ended) and not ended[-1]["reply_markup"]["inline_keyboard"], ended[-1:] )

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
