"""
wa_checker_bot.py — Tampilan WA Checker untuk bot Telegram (python-telegram-bot v20+).

Pasang di bot:
    from wa_checker_bot import register_wa_checker
    register_wa_checker(application)      # sebelum application.run_polling()

Cara pakai di Telegram:
    - Tekan tombol "📲 WA Checker" atau ketik /wa
    - Kirim nomor (format bebas: +62 / 08 / 62, per baris atau koma),
      atau kirim file .txt berisi daftar nomor
    - Bisa juga langsung: /wa 628123456789, 08987654321
"""

from __future__ import annotations

import html
import io
import os
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, ApplicationHandlerStop, CallbackQueryHandler,
                          CommandHandler, ContextTypes, MessageHandler, filters)

from wa_checker import CheckResult, ZapiChecker

BUTTON_TEXT = os.getenv("WA_CHECK_BUTTON", "📲 WA Checker")
MAX_NUMBERS = int(os.getenv("WA_CHECK_MAX", "500"))
LIST_LIMIT = 40          # nomor per daftar yang ditampilkan di chat
MSG_LIMIT = 3800         # batas aman panjang pesan Telegram (maks 4096)

_checker: ZapiChecker | None = None


def get_checker() -> ZapiChecker:
    global _checker
    if _checker is None:
        _checker = ZapiChecker.from_env()
    return _checker


# ---------------------------------------------------------------- teks

INTRO = (
    "📲 <b>WA Checker</b>\n"
    "Kirim nomor yang mau dicek, format bebas:\n"
    "• <code>+6281234567890</code> / <code>081234567890</code> / <code>6281234567890</code>\n"
    "• Satu per baris, atau dipisah koma\n"
    "• Atau kirim <b>file .txt</b> berisi daftar nomor\n\n"
    f"Maksimal <b>{MAX_NUMBERS}</b> nomor sekali cek. "
    "Duplikat dibuang otomatis.\n\n"
    "Ketik /batal untuk keluar."
)


def _bar(done: int, total: int, width: int = 12) -> str:
    filled = round(width * done / total) if total else width
    return "▰" * filled + "▱" * (width - filled)


def _pct(part: int, total: int) -> str:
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
        f"✅ Terdaftar: <b>{len(r.registered)}</b> ({_pct(len(r.registered), r.total)})",
        f"❌ Tidak terdaftar: <b>{len(r.not_registered)}</b> ({_pct(len(r.not_registered), r.total)})",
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
    if len(text) > MSG_LIMIT:  # jaga-jaga, potong & arahkan ke file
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


def result_keyboard(r: CheckResult) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("📄 Download hasil (.txt)", callback_data="wac:file")]]
    if r.registered:
        rows.append([InlineKeyboardButton(f"✅ Ambil {len(r.registered)} nomor terdaftar",
                                          callback_data="wac:ok")])
    if r.failed and len(r.failed) <= MAX_NUMBERS:
        rows.append([InlineKeyboardButton(f"🔁 Cek ulang {len(r.failed)} yang gagal",
                                          callback_data="wac:retry")])
    rows.append([InlineKeyboardButton("📲 Cek nomor lain", callback_data="wac:new")])
    return InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------- proses

async def run_check(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    chat = update.effective_chat
    count_guess = sum(1 for _ in filter(None, text.replace(",", "\n").splitlines()))
    if count_guess > MAX_NUMBERS * 2:
        await chat.send_message(f"⚠️ Terlalu banyak. Maksimal {MAX_NUMBERS} nomor sekali cek.")
        return

    from wa_checker import parse_numbers
    nums, invalid, dup = parse_numbers(text)
    if not nums:
        await chat.send_message(
            "⚠️ Tidak ada nomor valid yang terbaca.\nContoh: <code>6281234567890</code>",
            parse_mode=ParseMode.HTML)
        return
    if len(nums) > MAX_NUMBERS:
        await chat.send_message(
            f"⚠️ Ada {len(nums)} nomor, maksimal {MAX_NUMBERS}. Bagi jadi beberapa kali cek ya.")
        return

    msg = await chat.send_message(f"⏳ Mengecek {len(nums)} nomor…\n{_bar(0, len(nums))} 0%")
    last_edit = [0.0]

    async def progress(done, total):
        if time.monotonic() - last_edit[0] < 1.5 and done < total:
            return
        last_edit[0] = time.monotonic()
        try:
            await msg.edit_text(f"⏳ Mengecek {total} nomor…\n{_bar(done, total)} "
                                f"{_pct(done, total)} ({done}/{total})")
        except Exception:
            pass

    try:
        res = await get_checker().check(text, progress=progress)
    except ValueError as e:  # konfigurasi .env kosong
        await msg.edit_text(f"⚠️ Konfigurasi belum lengkap: {e}")
        return

    context.user_data["wac_last"] = res
    report, need_file = format_report(res)
    try:
        await msg.delete()
    except Exception:
        pass
    await chat.send_message(report, parse_mode=ParseMode.HTML,
                            reply_markup=result_keyboard(res))
    if need_file:
        await send_file(chat, res)


async def send_file(chat, res: CheckResult, only_registered: bool = False):
    if only_registered:
        data = "\n".join(res.registered).encode()
        name = f"wa_terdaftar_{time.strftime('%Y%m%d_%H%M')}.txt"
        caption = f"✅ {len(res.registered)} nomor terdaftar"
    else:
        data = build_file(res)
        name = f"hasil_wa_checker_{time.strftime('%Y%m%d_%H%M')}.txt"
        caption = "📄 Hasil lengkap WA Checker"
    await chat.send_document(InputFile(io.BytesIO(data), filename=name), caption=caption)


# ---------------------------------------------------------------- handler

async def cmd_wa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = " ".join(context.args or []) if update.message and update.message.text.startswith("/") else ""
    if args.strip():
        await run_check(update, context, args)
        raise ApplicationHandlerStop
    context.user_data["wac_mode"] = True
    await update.effective_chat.send_message(INTRO, parse_mode=ParseMode.HTML)
    raise ApplicationHandlerStop  # supaya handler WA Checker lama tidak ikut membalas


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.pop("wac_mode", None):
        await update.effective_chat.send_message("✅ Keluar dari WA Checker.")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("wac_mode"):
        return  # bukan mode WA Checker, biarkan handler lain yang jalan
    text = update.message.text or ""
    if text == BUTTON_TEXT:
        return
    if not any(ch.isdigit() for ch in text):
        context.user_data["wac_mode"] = False  # tombol menu lain ditekan -> keluar dari mode
        return
    context.user_data["wac_mode"] = False
    await run_check(update, context, text)
    raise ApplicationHandlerStop


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("wac_mode"):
        return
    doc = update.message.document
    if not doc.file_name or not doc.file_name.lower().endswith((".txt", ".csv")):
        await update.message.reply_text("⚠️ Kirim file .txt atau .csv ya.")
        raise ApplicationHandlerStop
    if doc.file_size and doc.file_size > 1_000_000:
        await update.message.reply_text("⚠️ File terlalu besar (maks 1 MB).")
        raise ApplicationHandlerStop
    f = await doc.get_file()
    text = (await f.download_as_bytearray()).decode("utf-8", "replace")
    context.user_data["wac_mode"] = False
    await run_check(update, context, text)
    raise ApplicationHandlerStop


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    action = q.data.split(":", 1)[1]
    res: CheckResult | None = context.user_data.get("wac_last")
    await q.answer()
    if action == "new":
        context.user_data["wac_mode"] = True
        await q.message.chat.send_message(INTRO, parse_mode=ParseMode.HTML)
        return
    if res is None:
        await q.message.chat.send_message("⚠️ Hasil sudah kedaluwarsa, silakan cek ulang.")
        return
    if action == "file":
        await send_file(q.message.chat, res)
    elif action == "ok":
        await send_file(q.message.chat, res, only_registered=True)
    elif action == "retry":
        await run_check(update, context, "\n".join(res.failed))


def register_wa_checker(app: Application):
    """Daftarkan semua handler WA Checker. Group -1 = dicek lebih dulu dari handler lain."""
    app.add_handler(CommandHandler(["wa", "wacheck"], cmd_wa), group=-1)
    app.add_handler(CommandHandler("batal", cmd_cancel), group=-1)
    app.add_handler(MessageHandler(filters.Text([BUTTON_TEXT]), cmd_wa), group=-1)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text), group=-1)
    app.add_handler(MessageHandler(filters.Document.ALL, on_document), group=-1)
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^wac:"), group=-1)
