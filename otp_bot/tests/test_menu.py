import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from bot import setup_menu  # noqa: E402
fails = []
def check(n, c, e=""):
    print(("PASS " if c else "FAIL ") + n, "" if c else f"-> {e}")
    if not c: fails.append(n)
class T:
    def __init__(self, bad=()): self.calls, self.bad = [], set(bad)
    def call(self, m, **kw):
        if kw.get("scope", {}).get("chat_id") in self.bad: raise RuntimeError("chat not found")
        self.calls.append((m, kw)); return True
t = T(); setup_menu(t, [111])
cmds = [(m, kw) for m, kw in t.calls if m == "setMyCommands"]
check("menu umum: /start 'Menu Utama' untuk chat pribadi", cmds[0][1]["scope"]["type"] == "all_private_chats" and cmds[0][1]["commands"][0] == {"command": "start", "description": "Menu Utama"} and "bantuan" in [c["command"] for c in cmds[0][1]["commands"]], cmds[0])
check("tombol menu = daftar perintah", ("setChatMenuButton", {"menu_button": {"type": "commands"}}) in t.calls, t.calls)
check("admin dapat /diag & /guard, user biasa tidak", {"diag", "guard"} <= {c["command"] for c in cmds[1][1]["commands"]} and not {"diag", "guard"} & {c["command"] for c in cmds[0][1]["commands"]}, cmds)
t2 = T(bad=[111]); setup_menu(t2, [111, 222])
check("admin gagal tidak membatalkan yang lain", sum(1 for m, kw in t2.calls if m == "setMyCommands") == 2, t2.calls)
import bot as B  # noqa: E402
check("petunjuk OTP: pendek menyebut muncul otomatis, lengkap ada 3 langkah", "muncul otomatis" in B.GUIDE_SHORT and all(x in B.GUIDE_FULL for x in ("1️⃣", "2️⃣", "3️⃣", "Change Number")))
sys.exit(1 if fails else 0)
