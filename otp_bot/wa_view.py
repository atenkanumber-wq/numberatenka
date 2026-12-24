"""Tampilan WA Checker untuk bot Telegram OTP (sistem polling tgapi).

Logika cek ada di wa_checker.py (get_checker). File ini hanya menyusun teks HTML,
file hasil .txt, dan tombol inline, meniru wa_checker_bot.py.
"""
import html
import time

from wa_checker import CheckResult

LIST_LIMIT = 40     # nomor per daftar yang tampil di chat
MSG_LIMIT = 3800    # batas aman panjang pesan Telegram (maks 4096)
MAX_NUMBERS = 5000  # maksimal nomor sekali cek


def bar(done: int, total: int, width: int = 12) -> str:
    filled = round(width * done / total) if total else width
    return "▰" * filled + "▱" * (width - filled)


def pct(part: int, total: int) -> str:
    return f"{(100 * part / total):.0f}%" if total else "0%"


def _code_list(nums: list, limit: int = LIST_LIMIT) -> str:
    shown = "\n".join(f"<code>{html.escape(n)}</code>" for n in nums[:limit])
    if len(nums) > limit:
        shown += f"\n<i>…dan {len(nums) - limit} lainnya (lihat file hasil)</i>"
    return shown


def format_report(r: CheckResult) -> tuple[str, bool]:
    """Return (teks HTML, perlu_file). perlu_file=True kalau daftar terpotong."""
    lines = [
        "📲 <b>Hasil WA Checker</b>",
        "━━━━━━━━━━━━━━━",
        f"✅ Terdaftar: <b>{len(r.registered)}</b> ({pct(len(r.registered), r.total)})",
        f"❌ Tidak terdaftar: <b>{len(r.not_registered)}</b> ({pct(len(r.not_registered), r.total)})",
    ]
    if r.failed:
        lines.append(f"⚠️ Gagal dicek: <b>{len(r.failed)}</b>")
    if r.invalid:
        lines.append(f"🚫 Format salah: <b>{len(r.invalid)}</b>")
    if r.duplicates:
        lines.append(f"♻️ Duplikat dibuang: <b>{r.duplicates}</b>")
    lines.append(f"⏱ {r.seconds:.1f} detik")

    if r.registered:
        lines += ["", "✅ <b>Terdaftar</b>", _code_list(r.registered)]
    if r.not_registered:
        lines += ["", "❌ <b>Tidak terdaftar</b>", _code_list(r.not_registered)]
    if r.failed:
        lines += ["", "⚠️ <b>Gagal dicek</b>", _code_list(r.failed, 15)]
        if r.error_reason:
            lines.append(f"<i>Penyebab: {html.escape(r.error_reason)}</i>")
    if r.invalid:
        lines += ["", "🚫 <b>Format salah</b>",
                  "\n".join(html.escape(x) for x in r.invalid[:10])]

    text = "\n".join(lines)
    truncated = any(len(x) > LIST_LIMIT for x in (r.registered, r.not_registered)) \
        or len(r.failed) > 15
    if len(text) > MSG_LIMIT:
        text = text[:MSG_LIMIT].rsplit("\n", 1)[0] + "\n<i>…terpotong, lihat file hasil</i>"
        truncated = True
    return text, truncated


def build_file(r: CheckResult) -> bytes:
    parts = [f"HASIL WA CHECKER - {time.strftime('%d-%m-%Y %H:%M')}",
             f"Terdaftar: {len(r.registered)} | Tidak terdaftar: {len(r.not_registered)} | "
             f"Gagal: {len(r.failed)} | Format salah: {len(r.invalid)}", ""]
    for title, nums in (("TERDAFTAR", r.registered), ("TIDAK TERDAFTAR", r.not_registered),
                        ("GAGAL DICEK", r.failed), ("FORMAT SALAH", r.invalid)):
        if nums:
            parts += [f"=== {title} ({len(nums)}) ===", *nums, ""]
    if r.error_reason:
        parts.append(f"Penyebab gagal: {r.error_reason}")
    return "\n".join(parts).encode("utf-8")


def result_markup(r: CheckResult, max_retry: int = 5000) -> dict:
    """Tombol inline di bawah laporan (callback_data diawali wac:)."""
    rows = [[{"text": "📄 Download hasil (.txt)", "callback_data": "wac:file"}]]
    if r.registered:
        rows.append([{"text": f"✅ Ambil {len(r.registered)} nomor terdaftar",
                      "callback_data": "wac:ok"}])
    if r.failed and len(r.failed) <= max_retry:
        rows.append([{"text": f"🔁 Cek ulang {len(r.failed)} yang gagal",
                      "callback_data": "wac:retry"}])
    rows.append([{"text": "📲 Cek nomor lain", "callback_data": "wac:new"}])
    return {"inline_keyboard": rows}
