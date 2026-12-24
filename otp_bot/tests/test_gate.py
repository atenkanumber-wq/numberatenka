"""Uji fitur wajib join (force join). Jalankan: python tests/test_gate.py"""
import os
import sys

os.environ.update(
    PROVIDER="mock", DB_PATH=":memory:",
    FORCE_JOIN="-9242231970|GRUP OTP ; -1005940010868|GRUP ATENKA|https://t.me/atenka",
)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import config  # noqa: E402
from bot import Bot  # noqa: E402
from db import DB  # noqa: E402
from gate import Gate  # noqa: E402
from providers import make_provider  # noqa: E402
from tgapi import TgError  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else f"-> {extra}")
    if not cond:
        fails.append(name)


OTP, ATENKA = -1009242231970, -1005940010868
check("config: ID -9242231970 dinormalisasi jadi -100…",
      [c["chat"] for c in config.FORCE_JOIN] == [OTP, ATENKA]
      and [c["label"] for c in config.FORCE_JOIN] == ["GRUP OTP", "GRUP ATENKA"]
      and config.FORCE_JOIN[1]["url"] == "https://t.me/atenka", config.FORCE_JOIN)


class StubTg:
    def __init__(self):
        self.members = {}        # (chat, user) -> status | "ERR"
        self.sent, self.edits, self.answers, self.calls = [], [], [], []
        self.chat_info = {OTP: {"title": "otp"}, ATENKA: {"username": "atenka_pub"}}
        self.n = 0

    def call(self, method, **p):
        self.calls.append((method, p))
        if method == "getChatMember":
            st = self.members.get((p["chat_id"], p["user_id"]), "left")
            if st == "ERR":
                raise TgError("Bad Request: chat not found", 400)
            if st == "restricted_out":
                return {"status": "restricted", "is_member": False}
            return {"status": st}
        if method == "getChat":
            return self.chat_info[p["chat_id"]]
        if method == "createChatInviteLink":
            return {"invite_link": "https://t.me/+PRIVATE123"}
        if method == "getMe":
            return {"id": 999, "username": "mybot"}
        if method == "approveChatJoinRequest":
            if p["chat_id"] == -1007:
                raise TgError("Not enough rights to manage chat join requests", 400)
            self.approved = getattr(self, "approved", []) + [(p["chat_id"], p["user_id"])]
            return True
        raise AssertionError(method)

    def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw))
        return {"message_id": self.n}

    def edit_message(self, chat_id, message_id, text, **kw):
        self.edits.append((message_id, text, kw))

    def answer_callback(self, cid, text="", alert=False):
        self.answers.append((text, alert))

    def n_member_calls(self):
        return sum(1 for m, _ in self.calls if m == "getChatMember")


tg = StubTg()
gate = Gate(tg, config.FORCE_JOIN)
bot = Bot(tg, DB(":memory:"), make_provider(), None, gate)
U = {"id": 42, "first_name": "Budi"}


def say(text, user=U):
    bot.handle({"update_id": 1, "message": {"from": user, "chat": {"id": user["id"]}, "text": text}})


def tap(data, mid=10, user=U):
    bot.handle({"update_id": 1, "callback_query": {"id": "cb", "from": user, "data": data,
                                                    "message": {"message_id": mid, "chat": {"id": user["id"]}}}})


def btns(kw):
    return [b for row in kw["reply_markup"]["inline_keyboard"] for b in row]


# 1) belum join apa pun
say("/start")
chat, text, kw = tg.sent[-1]
b = btns(kw)
check("/start belum join → pesan wajib join", "join" in text.lower() and "Refresh" in text, text)
check("2 tombol JOIN (url) + Refresh", [x["text"] for x in b] == ["🔗 JOIN GRUP OTP", "🔗 JOIN GRUP ATENKA", "🔄 Refresh"], b)
check("URL: config dipakai; publik → t.me/username? (config menang)", b[1]["url"] == "https://t.me/atenka", b[1])
check("URL grup privat → link undangan buatan bot", b[0]["url"] == "https://t.me/+PRIVATE123", b[0])
check("belum ada sapaan/menu", not any("Halo" in s[1] for s in tg.sent))

# 2) menu & callback diblokir
say("📱 Get Number")
check("menu diblokir sebelum join", "join" in tg.sent[-1][1].lower() and not any("Pilih Service" in s[1] for s in tg.sent))
tap("s:whatsapp")
check("callback diblokir + alert", tg.answers[-1][1] is True and "Join dulu" in tg.answers[-1][0], tg.answers[-1])

# 3) join 1 dari 2 → Refresh
tg.members[(OTP, 42)] = "member"
tap("jn", mid=77)
check("Refresh (join sebagian) → alert belum lengkap", tg.answers[-1][1] is True and "belum join" in tg.answers[-1][0], tg.answers[-1])
mid, text, kw = tg.edits[-1]
check("pesan di-edit: hanya sisa grup (ATENKA)", mid == 77 and [x["text"] for x in btns(kw)] == ["🔗 JOIN GRUP ATENKA", "🔄 Refresh"], btns(kw))

# 4) join semua → Refresh → lolos
tg.members[(ATENKA, 42)] = "administrator"
nsent = len(tg.sent)
tap("jn", mid=77)
check("Refresh lengkap → verifikasi berhasil", "Verifikasi berhasil" in tg.edits[-1][1] and tg.answers[-1] == ("✅ Verifikasi berhasil", False), (tg.edits[-1], tg.answers[-1]))
check("lalu kirim sapaan + reply keyboard", len(tg.sent) == nsent + 1 and "Halo" in tg.sent[-1][1]
      and "keyboard" in tg.sent[-1][2]["reply_markup"], tg.sent[-1])

# 5) setelah join: bisa pakai bot; cache mengurangi panggilan API
before = tg.n_member_calls()
say("📱 Get Number")
say("📱 Get Number")
check("setelah join menu jalan (Pilih Service)", "Pilih Service" in tg.sent[-1][1], tg.sent[-1][1])
check("cache keanggotaan: 0 panggilan getChatMember baru", tg.n_member_calls() == before, tg.n_member_calls() - before)

# 6) user keluar grup → Refresh paksa mendeteksi (cache diabaikan)
tg.members[(OTP, 42)] = "left"
tap("jn", mid=78)
check("keluar grup terdeteksi saat Refresh", tg.answers[-1][1] is True and any("OTP" in x["text"] for x in btns(tg.edits[-1][2])), tg.edits[-1])

# 7) restricted non-member, creator, kicked
for st, expect_blocked in [("restricted_out", True), ("creator", False), ("kicked", True)]:
    gate._ok.clear()
    tg.members.update({(OTP, 5): st, (ATENKA, 5): "member"})
    blocked = bool(gate.missing(5, fresh=True))
    check(f"status {st} → {'diblokir' if expect_blocked else 'lolos'}", blocked == expect_blocked)

# 8) bot bukan admin / ID salah → fail-closed (tidak bisa dilewati)
tg.members.update({(OTP, 6): "ERR", (ATENKA, 6): "member"})
check("error API (bot bukan admin) → tetap diblokir", [c["label"] for c in gate.missing(6, fresh=True)] == ["GRUP OTP"])

# 9) URL publik (tanpa URL config) memakai @username
g2 = Gate(tg, [{"chat": ATENKA, "label": "X", "url": ""}])
check("grup publik → https://t.me/<username>", g2.join_url(g2.chats[0]) == "https://t.me/atenka_pub")

# 10) check_setup tidak crash walau error
tg.members.update({(OTP, 999): "member", (ATENKA, 999): "ERR"})
try:
    gate.check_setup(); ok = True
except Exception as e:
    ok = False
check("check_setup tahan error", ok)

# 11) tanpa FORCE_JOIN tidak ada gate
bot2 = Bot(StubTg(), DB(":memory:"), make_provider())
bot2.handle({"update_id": 1, "message": {"from": U, "chat": {"id": 42}, "text": "/start"}})
check("tanpa gate: /start langsung sapaan", "Halo" in bot2.tg.sent[-1][1])

# 12) /cekjoin: diagnosa, jalan walau belum join
tg.members.update({(OTP, 77): "left", (ATENKA, 77): "ERR"})
n = len(tg.sent)
say("/cekjoin", user={"id": 77, "first_name": "Z"})
t = tg.sent[-1][1]
check("/cekjoin tampil walau belum join (tanpa tombol JOIN)", len(tg.sent) == n + 1 and "AKTIF" in t and "reply_markup" not in tg.sent[-1][2], t)
check("/cekjoin: ❌ belum join & ⚠️ error API", "❌ GRUP OTP" in t and "⚠️ GRUP DISKUSI" in t or "⚠️ GRUP ATENKA" in t, t)
tg.members.update({(OTP, 78): "member", (ATENKA, 78): "member"})
say("/cekjoin", user={"id": 78, "first_name": "Y"})
check("/cekjoin: semua ✅ + penjelasan", tg.sent[-1][1].count("✅ GRUP") == 2 and "BELUM join" in tg.sent[-1][1], tg.sent[-1][1])
bot2.handle({"update_id": 1, "message": {"from": U, "chat": {"id": 42}, "text": "/cekjoin"}})
check("/cekjoin tanpa gate → NONAKTIF", "NONAKTIF" in bot2.tg.sent[-1][1], bot2.tg.sent[-1][1])

# 13) auto-approve permintaan masuk
def jr(chat_id, uid, **extra):
    bot.handle({"update_id": 1, "chat_join_request": {"chat": {"id": chat_id, "title": "t", **extra}, "from": {"id": uid}, "user_chat_id": uid}})


config.AUTO_APPROVE_JOIN = True  # default mati; di sini diuji dalam keadaan menyala
jr(OTP, 501)
check("join request grup wajib-join disetujui otomatis", getattr(tg, "approved", []) == [(OTP, 501)], getattr(tg, "approved", None))
jr(-1009999999999, 502)
check("join request grup lain diabaikan", (-1009999999999, 502) not in getattr(tg, "approved", []))
config.AUTO_APPROVE_JOIN = False
jr(ATENKA, 503)
check("AUTO_APPROVE_JOIN=0 → tidak disetujui", (ATENKA, 503) not in tg.approved)
config.AUTO_APPROVE_JOIN = True
g3 = Gate(tg, [{"chat": -1007, "label": "Z", "url": ""}])
check("gagal approve (bot bukan admin) tidak crash", g3.approve_request({"chat": {"id": -1007}, "from": {"id": 9}}) is False)
g4 = Gate(tg, [{"chat": "@grupku", "label": "P", "url": ""}])
check("cocok via @username", g4.covers({"id": -100555, "username": "Grupku"}) is True)

print("\nTOTAL GAGAL:", len(fails), fails)
sys.exit(1 if fails else 0)
