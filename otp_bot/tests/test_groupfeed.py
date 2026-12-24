"""Uji siaran OTP ke grup. Jalankan: python tests/test_groupfeed.py"""
import os
import sys
import time

os.environ.update(DB_PATH=":memory:", PROVIDER="mock", EDIT_INTERVAL="999", OTP_NOTIFY="0")   # tes ini hanya mengukur postingan ke grup
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from groupfeed import GroupFeed, detect_lang, format_post, mask_number  # noqa: E402
from providers import Country, Num, Provider, Service  # noqa: E402
from tgapi import TgError  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


class StubTg:
    def __init__(self):
        self.sent, self.edits, self.n = [], [], 0
        self.fail_for = set()

    def send_message(self, chat_id, text, **kw):
        if chat_id in self.fail_for:
            raise TgError("Forbidden: bot is not a member of the channel chat", 403)
        self.n += 1
        self.sent.append((chat_id, text, kw.get("reply_markup")))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text))
        return True

    def answer_callback(self, *a, **k):
        pass


class FakeProvider(Provider):
    def __init__(self):
        self.otps, self.texts, self.n = {}, {}, 0

    def services(self): return [Service("whatsapp", "WHATSAPP", 10)]
    def countries(self, s): return [Country("MA", "MAROKO", 10)]

    def acquire(self, service, country, count):
        out = []
        for _ in range(count):
            self.n += 1
            num = f"+21276123{self.n:04d}"
            out.append(Num(num, num[1:]))
        return out

    def poll(self, refs): return {r: c for r, c in self.otps.items() if r in refs}
    def sms_text(self, ref): return self.texts.get(ref, "")


def wait_for(cond, t=5):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------ unit
check("mask_number", mask_number("+212761230828") == "+2127🚀0828" and mask_number("212761230828") == "+2127🚀0828")
check("bahasa Arab", detect_lang("رمز التحقق الخاص بك هو 453102") == "AR")
check("bahasa Prancis", detect_lang("Votre code de vérification est 014500, ne partagez pas") == "FR")
check("bahasa Inggris", detect_lang("Your WhatsApp code 574-207. Don't share it") == "EN")
check("bahasa Indonesia", detect_lang("Kode verifikasi Anda 123456, jangan bagikan") == "ID")
check("default EN bila kosong", detect_lang("") == "EN")

text, mk = format_post({"service": "whatsapp", "country_iso": "MA", "number": "+212761230828", "code": "574207",
                        "text": "Votre code est 574207"}, "https://t.me/mybot", "https://t.me/diskusi")
check("format pesan seperti screenshot", text == "🇲🇦 MA | 📱 +2127🚀0828 #FR", text)
rows = mk["inline_keyboard"]
check("tombol: kode(salin) + Number + Diskusi",
      rows[0][0] == {"text": "574207", "copy_text": {"text": "574207"}}
      and [b["text"] for b in rows[1]] == ["Number", "Diskusi"]
      and rows[1][0]["url"] == "https://t.me/mybot" and rows[1][1]["url"] == "https://t.me/diskusi", rows)
_, mk2 = format_post({"service": "x", "country_iso": "P999", "number": "+99912345678", "code": "1"}, "", "")
check("tanpa link → hanya tombol kode; negara tak dikenal aman", len(mk2["inline_keyboard"]) == 1)

# ------------------------------------------------------------ integrasi dgn Bot
tg = StubTg()
feed = GroupFeed(tg, [-1001111, "@grupdiskusi"], "https://t.me/mybot", "https://t.me/diskusi", interval=0)
feed.start()
prov = FakeProvider()
bot = Bot(tg, DB(":memory:"), prov, feed)
bot.on_callback({"id": "c", "from": {"id": 1}, "data": "c:whatsapp:MA", "message": {"message_id": 9, "chat": {"id": 1}}})
s = bot.db.active_session_of(1)
n = bot.db.active_numbers(s["id"])
check("belum ada OTP → grup belum menerima apa-apa", len(tg.sent) == 0)

prov.otps[n[0]["ref"]] = "574207"
prov.texts[n[0]["ref"]] = "رمز التحقق 574207"
bot.watch_once()
check("OTP masuk → diposting ke SEMUA target grup", wait_for(lambda: len(tg.sent) == 2), tg.sent)
chats = [c for c, _, _ in tg.sent]
check("target: grup OTP + grup diskusi", chats == [-1001111, "@grupdiskusi"], chats)
check("isi posting: nomor disamarkan, #AR, tombol salin kode",
      "+2127🚀0001 #AR" in tg.sent[0][1] and tg.sent[0][2]["inline_keyboard"][0][0]["copy_text"]["text"] == "574207", tg.sent[0])
check("nomor asli TIDAK bocor ke grup", n[0]["number"] not in tg.sent[0][1] and n[0]["number"] not in str(tg.sent[0][2]))

bot.watch_once(); bot.watch_once()
time.sleep(0.4)
check("OTP sama tidak diposting ulang", len(tg.sent) == 2, len(tg.sent))

prov.otps[n[0]["ref"]] = "998877"  # resend
prov.texts[n[0]["ref"]] = "Your code is 998877"
bot.watch_once()
check("resend OTP diposting lagi", wait_for(lambda: len(tg.sent) == 4), len(tg.sent))

# dua nomor sekaligus
prov.otps[n[1]["ref"]] = "111222"
prov.otps[n[2]["ref"]] = "333444"
bot.watch_once()
check("2 OTP baru → 2 posting × 2 grup", wait_for(lambda: len(tg.sent) == 8), len(tg.sent))

# grup gagal (bot bukan admin) tidak menghentikan bot / grup lain
tg.fail_for.add(-1001111)
before = len(tg.sent)
prov.otps[n[3]["ref"]] = "555666"
bot.watch_once()
check("grup error tidak mengganggu grup lain & bot", wait_for(lambda: len(tg.sent) == before + 1)
      and tg.sent[-1][0] == "@grupdiskusi", tg.sent[before:])
check("OTP tetap tersimpan di bot walau grup gagal", bot.db.active_numbers(s["id"])[3]["otp"] == "555666")

feed.stop.set()
print("\nTOTAL GAGAL:", len(fails), fails)

# --- getMe gagal saat start: tombol Number muncul lagi setelah getMe pulih ---
class _FlakyTg(StubTg):
    def __init__(self):
        super().__init__(); self.me_fail = True
    def call(self, method, **kw):
        if method == "getMe":
            if self.me_fail:
                raise RuntimeError("jaringan")
            return {"username": "otp_test_bot"}
        return {}
ftg = _FlakyTg()
fg = GroupFeed(ftg, [-1001], "", "https://t.me/diskusi", 0.01)
fg.start()
fg.push({"number": "+212761230828", "code": "111111", "service": "whatsapp", "country_iso": "MA", "text": "code"})
time.sleep(0.6)
r1 = [[b["text"] for b in row] for row in ftg.sent[-1][2]["inline_keyboard"]]
check("getMe gagal: tombol Diskusi saja, tidak crash", r1[-1] == ["Diskusi"], r1)
ftg.me_fail = False; fg._url_try = 0
fg.push({"number": "+212761230828", "code": "222222", "service": "whatsapp", "country_iso": "MA", "text": "code"})
time.sleep(0.6)
r2 = [[b["text"] for b in row] for row in ftg.sent[-1][2]["inline_keyboard"]]
check("getMe pulih: tombol Number muncul lagi tanpa restart", r2[-1] == ["Number", "Diskusi"], r2)
fg.stop.set()

# --- tiap grup/channel dikirim BERSAMAAN (tidak antre di belakang grup lain) ---
ptg = StubTg()
pf = GroupFeed(ptg, [-1001, -1002, -1003], "https://t.me/bot", "https://t.me/d", 0.5)
pf.start()
t0 = time.time()
for i in range(2):
    pf.push({"number": f"+21276123{i:04d}", "code": f"11111{i}", "service": "whatsapp", "country_iso": "MA", "text": "code"})
time.sleep(0.4)
first = [x for x in ptg.sent if True]
check("OTP pertama sampai ke 3 grup serentak (<0,4 dtk, bukan 3 x jeda)", len(first) == 3 and time.time() - t0 < 0.9, (len(first), time.time() - t0))
time.sleep(0.8)
check("OTP kedua juga sampai ke ketiga grup (jeda per grup, bukan per kiriman)", len(ptg.sent) == 6, len(ptg.sent))
pf.stop.set()

sys.exit(1 if fails else 0)
