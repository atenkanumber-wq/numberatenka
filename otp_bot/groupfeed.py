"""Siaran OTP ke grup/channel Telegram (format seperti grup "SenkuOtp").

Contoh pesan:
    🇲🇦 MA | 📱 +2127🚀0828 #AR
    [ 574-207 ]            <- tombol, tap = salin kode
    [ Number ] [ Diskusi ] <- link ke bot & grup diskusi

Nomor selalu disamarkan (digit tengah diganti 🚀), hanya kodenya yang tampil.
Pengiriman lewat antrean + jeda agar tidak kena rate limit Telegram (maks ±20 pesan/menit per grup).
"""
import html
import logging
import queue
import re
import threading
import time

from countries import flag
from tgapi import Tg, TgError

log = logging.getLogger("groupfeed")

SERVICE_EMOJI = {
    "whatsapp": "📱", "telegram": "✈️", "facebook": "📘", "instagram": "📸", "tiktok": "🎵",
    "google": "🔍", "gmail": "🔍", "twitter": "🐦", "x": "🐦", "snapchat": "👻", "discord": "🎮",
    "line": "💬", "viber": "📞", "amazon": "📦", "paypal": "💳", "uber": "🚗", "shopee": "🛍️",
}

SERVICE_NAME = {"whatsapp": "WhatsApp", "tiktok": "TikTok", "shopee": "Shopee", "google": "Google", "telegram": "Telegram",
                "facebook": "Facebook", "instagram": "Instagram", "gmail": "Gmail", "twitter": "Twitter", "paypal": "PayPal"}


def service_label(code: str) -> str:
    """Nama layanan untuk ditampilkan: 'whatsapp' → 'WhatsApp'."""
    c = str(code or "").strip().lower()
    return SERVICE_NAME.get(c) or (c.title() if c else "")

_LANG_WORDS = {
    "FR": {"votre", "est", "vous", "ne", "pas", "partagez", "avec", "pour", "utilisez", "confirmation", "le", "la"},
    "ES": {"tu", "es", "tus", "código", "codigo", "no", "compartas", "para", "verificación", "su", "con"},
    "PT": {"seu", "sua", "não", "compartilhe", "verificação", "é", "para", "com"},
    "ID": {"kode", "jangan", "anda", "rahasia", "verifikasi", "untuk", "adalah", "bagikan", "ini", "kamu"},
    "EN": {"your", "is", "code", "do", "not", "share", "verification", "use", "to", "the", "don't", "with"},
}


def detect_lang(text: str) -> str:
    """Tebak bahasa SMS untuk hashtag (#AR, #FR, #EN, ...). Heuristik sederhana."""
    t = text or ""
    if re.search(r"[؀-ۿ]", t):
        return "AR"
    if re.search(r"[Ѐ-ӿ]", t):
        return "RU"
    if re.search(r"[一-鿿]", t):
        return "ZH"
    if re.search(r"[฀-๿]", t):
        return "TH"
    words = set(re.findall(r"[a-zà-ÿ']+", t.lower()))
    scores = {lang: len(words & ws) for lang, ws in _LANG_WORDS.items()}
    best = max(scores.values())
    if best == 0:
        return "EN"
    return "EN" if scores["EN"] == best else max(scores, key=scores.get)


def mask_number(number: str) -> str:
    """+212761230828 → +2127🚀0828"""
    n = number if number.startswith("+") else "+" + number
    return n[:5] + "🚀" + n[-4:] if len(n) > 9 else n


def format_post(ev: dict, bot_url: str = "", discuss_url: str = "") -> tuple[str, dict]:
    iso = ev.get("country_iso", "")
    code = ev["code"]
    label = iso if len(iso) == 2 and iso.isalpha() else "--"
    emoji = SERVICE_EMOJI.get(ev.get("service", ""), "🔹")
    text = f"{flag(iso)} {html.escape(label)} | {emoji} {html.escape(mask_number(ev['number']))} #{detect_lang(ev.get('text', ''))}"
    svc = service_label(ev.get("service", ""))
    if svc:
        text += f"\n🔐 Kode OTP layanan <b>{html.escape(svc)}</b>"
    rows = [[{"text": code, "copy_text": {"text": code}}]]
    links = []
    if bot_url:
        links.append({"text": "Number", "url": bot_url, "style": "success"})
    if discuss_url:
        links.append({"text": "Diskusi", "url": discuss_url, "style": "primary"})
    if links:
        rows.append(links)
    return text, {"inline_keyboard": rows}


class GroupFeed:
    def __init__(self, tg: Tg, chat_ids: list, bot_url: str = "", discuss_url: str = "",
                 interval: float = 3.2, button_style: bool = True):
        self.tg, self.chat_ids = tg, chat_ids
        self._url_try = 0.0
        self.bot_url, self.discuss_url = bot_url, discuss_url
        self.interval, self.button_style = interval, button_style
        self.q: queue.Queue = queue.Queue(maxsize=500)
        self._cq: dict = {}                     # chat_id -> antrean & pekerja sendiri (tiap grup/channel dikirim BERSAMAAN, tidak antre di belakang yang lain)
        self._cq_lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="groupfeed")

    def start(self):
        self.thread.start()
        log.info("Siaran grup aktif → %s", ", ".join(map(str, self.chat_ids)))

    def push(self, ev: dict):
        """Dipanggil saat OTP masuk. Tidak pernah memblokir bot; bila antrean penuh, event terlama dibuang."""
        try:
            self.q.put_nowait(ev)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(ev)
            except (queue.Empty, queue.Full):
                pass

    def post_text(self, text: str, markup: dict | None = None, chats: list | None = None):
        """Posting teks biasa (Live Traffic per jam, NEW STOCK ADD) lewat antrean & batas laju yang sama dengan postingan OTP.
        markup = tombol inline opsional; chats = tujuan khusus (default: semua grup siaran)."""
        self.push({"_text": text, "_markup": markup, "_chats": chats})

    def _ensure_bot_url(self):
        """Tombol Number butuh https://t.me/<username bot>. Bila getMe gagal saat start, coba lagi (maks 1x per 30 detik)."""
        if self.bot_url or time.time() - self._url_try < 30:
            return
        self._url_try = time.time()
        try:
            self.bot_url = "https://t.me/" + self.tg.call("getMe")["username"]
            log.info("Link tombol Number didapat: %s", self.bot_url)
        except Exception as e:
            log.warning("getMe masih gagal, tombol Number belum tampil: %s", e)

    def _send(self, chat_id, text, markup):
        for attempt in range(2):
            try:
                self.tg.send_message(chat_id, text, **({"reply_markup": markup} if markup else {}))
                return
            except TgError as e:
                if e.retry_after and attempt == 0:
                    time.sleep(min(e.retry_after, 60))
                    continue
                log.warning("gagal kirim ke grup %s: %s (pastikan bot admin di grup itu)", chat_id, e)
                return

    def _run(self):
        while not self.stop.is_set():
            try:
                ev = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                if "_text" in ev:
                    text, markup = ev["_text"], ev.get("_markup")
                else:
                    self._ensure_bot_url()
                    text, markup = format_post(ev, self.bot_url, self.discuss_url)
                if markup and not self.button_style:
                    for row in markup["inline_keyboard"]:
                        for b in row:
                            b.pop("style", None)
                for chat_id in (ev.get("_chats") or self.chat_ids):
                    self._enqueue(chat_id, text, markup)
            except Exception:
                log.exception("groupfeed error")

    def _enqueue(self, chat_id, text, markup):
        with self._cq_lock:
            q = self._cq.get(chat_id)
            if q is None:
                q = self._cq[chat_id] = queue.Queue(maxsize=300)
                threading.Thread(target=self._chat_worker, args=(chat_id, q), daemon=True, name=f"feed{chat_id}").start()
        try:
            q.put_nowait((text, markup))
        except queue.Full:
            try:
                q.get_nowait()
                q.put_nowait((text, markup))
            except (queue.Empty, queue.Full):
                pass

    def _chat_worker(self, chat_id, q):
        """Satu pekerja per grup/channel: jeda antar pesan hanya berlaku untuk grup itu sendiri (batas Telegram per chat)."""
        while not self.stop.is_set():
            try:
                text, markup = q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self._send(chat_id, text, markup)
            except Exception:
                log.exception("groupfeed error")
            time.sleep(self.interval)
