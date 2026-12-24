"""Wajib join grup/channel sebelum memakai bot (force join).

Alur: /start → bila belum join semua → tampil tombol "JOIN ..." + "Refresh".
Bot memeriksa keanggotaan lewat getChatMember. Bot HARUS admin di setiap grup/channel
yang diwajibkan, kalau tidak Telegram tidak mengizinkan pengecekan.
"""
import logging
import time

from tgapi import Tg, TgError

log = logging.getLogger("gate")

MEMBER_STATUSES = {"creator", "administrator", "member"}


class Gate:
    def __init__(self, tg: Tg, chats: list[dict], ttl: float = 60.0, button_style: bool = True):
        """chats: [{"chat": id/@username, "label": "GRUP OTP", "url": "" (opsional)}]"""
        self.tg, self.chats, self.ttl, self.button_style = tg, chats, ttl, button_style
        self._ok: dict[tuple, float] = {}   # (user_id, chat) -> waktu terakhir terverifikasi join
        self._urls: dict = {}               # chat -> link join (cache)

    # ---------------------------------------------------------------- cek
    def _is_member(self, chat, user_id: int) -> bool:
        try:
            m = self.tg.call("getChatMember", chat_id=chat, user_id=user_id)
        except TgError as e:
            # Umumnya: bot bukan admin di grup itu / ID grup salah. Fail-closed agar gate tidak bisa dilewati.
            log.warning("getChatMember(%s) gagal: %s — pastikan bot ADMIN di grup/channel itu", chat, e)
            return False
        st = m.get("status")
        return st in MEMBER_STATUSES or (st == "restricted" and bool(m.get("is_member")))

    def missing(self, user_id: int, fresh: bool = False) -> list[dict]:
        """Daftar grup yang belum di-join user. fresh=True mengabaikan cache (tombol Refresh)."""
        now, out = time.time(), []
        for c in self.chats:
            key = (user_id, c["chat"])
            if not fresh and now - self._ok.get(key, 0) < self.ttl:
                continue
            if self._is_member(c["chat"], user_id):
                self._ok[key] = now
            else:
                self._ok.pop(key, None)
                out.append(c)
        return out

    # -------------------------------------------------------------- tampilan
    def join_url(self, c: dict) -> str:
        """Prioritas: URL di config → @username publik → link undangan buatan bot → t.me/c/… (hanya anggota)."""
        if c.get("url"):
            return c["url"]
        chat = c["chat"]
        if chat in self._urls:
            return self._urls[chat]
        url = ""
        try:
            info = self.tg.call("getChat", chat_id=chat)
            if info.get("username"):
                url = f"https://t.me/{info['username']}"
            else:
                url = self.tg.call("createChatInviteLink", chat_id=chat, name="bot-gate").get("invite_link", "")
        except TgError as e:
            log.warning("tidak bisa membuat link join untuk %s: %s (isi URL di FORCE_JOIN)", chat, e)
        if not url and str(chat).startswith("-100"):
            url = f"https://t.me/c/{str(chat)[4:]}/1"
        if url:
            self._urls[chat] = url
        return url

    def view(self, missing: list[dict]) -> tuple[str, dict]:
        rows = []
        for c in missing:
            url = self.join_url(c)
            if url:
                b = {"text": f"🔗 JOIN {c['label']}", "url": url}
                if self.button_style:
                    b["style"] = "primary"
                rows.append([b])
        refresh = {"text": "🔄 Refresh", "callback_data": "jn"}
        if self.button_style:
            refresh["style"] = "success"
        rows.append([refresh])
        text = "Silakan join dulu lewat tombol di bawah ini.\nJika sudah join, tekan <b>Refresh</b>."
        return text, {"inline_keyboard": rows}

    def covers(self, chat: dict) -> bool:
        """Apakah chat (objek Telegram) termasuk grup/channel yang diwajibkan?"""
        uname = ("@" + chat["username"]).lower() if chat.get("username") else None
        return any(c["chat"] == chat.get("id") or (uname and str(c["chat"]).lower() == uname) for c in self.chats)

    def approve_request(self, req: dict) -> bool:
        """Setujui chat_join_request bila grupnya termasuk yang diwajibkan."""
        chat, user = req.get("chat", {}), req.get("from", {})
        if not self.covers(chat):
            return False
        try:
            self.tg.call("approveChatJoinRequest", chat_id=chat["id"], user_id=user["id"])
            log.info("Permintaan masuk disetujui: user %s → %s", user.get("id"), chat.get("title") or chat["id"])
            return True
        except TgError as e:
            log.warning("approveChatJoinRequest gagal (%s): %s — bot harus admin dengan izin 'Undang pengguna'", chat.get("id"), e)
            return False

    def diagnose(self, user_id: int) -> list[str]:
        """Status keanggotaan user per grup, termasuk error API (untuk perintah /cekjoin)."""
        lines = []
        for c in self.chats:
            try:
                m = self.tg.call("getChatMember", chat_id=c["chat"], user_id=user_id)
                st = m.get("status")
                ok = st in MEMBER_STATUSES or (st == "restricted" and bool(m.get("is_member")))
                lines.append(f"{'✅' if ok else '❌'} {c['label']} ({c['chat']}): {st}")
            except TgError as e:
                lines.append(f"⚠️ {c['label']} ({c['chat']}): gagal cek — {e.description} (bot belum admin / ID salah)")
        return lines

    # ----------------------------------------------------------------- setup
    def check_setup(self):
        """Dipanggil saat bot start: beri peringatan jelas bila bot bukan admin di grup yang diwajibkan."""
        try:
            me = self.tg.call("getMe")["id"]
        except Exception as e:
            log.warning("getMe gagal: %s", e)
            return
        for c in self.chats:
            try:
                st = self.tg.call("getChatMember", chat_id=c["chat"], user_id=me).get("status")
                if st not in ("administrator", "creator"):
                    log.warning("Bot BUKAN admin di %s (%s) → cek join tidak akan akurat", c["label"], c["chat"])
                else:
                    log.info("Force join aktif: %s (%s) OK", c["label"], c["chat"])
            except TgError as e:
                log.warning("Tidak bisa mengakses %s (%s): %s — periksa ID grup & jadikan bot admin", c["label"], c["chat"], e)
