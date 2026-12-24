"""Asisten bantuan otomatis (tanpa AI, tanpa biaya): jawaban dari kata kunci + menu topik.

Isi jawaban ditulis tetap (bukan karangan AI), jadi selalu sesuai aturan bot dan tidak menjanjikan hal yang tidak pasti.
"""
import re

GUIDE = (
    "📖 <b>Cara mengambil OTP</b>\n\n"
    "1️⃣ Tekan <b>Get Number</b>, pilih service lalu negara.\n"
    "2️⃣ Ketuk nomor untuk menyalinnya, masukkan ke aplikasi dan minta kode lewat <b>SMS</b>.\n"
    "3️⃣ <b>Tunggu di pesan nomor tadi</b>. Kode muncul otomatis sebagai tombol hijau 🔑, ketuk untuk menyalin.\n\n"
    "Lupa kodenya? Tekan <b>Cek OTP</b> di menu bawah."
)

# kode → (judul tombol, jawaban, kata kunci)
TOPICS = {
    "cara": ("📖 Cara pakai bot", GUIDE, ["cara", "mulai", "tutorial", "panduan", "pertama", "cara pakai", "cara kerja"]),
    "nokode": (
        "⏳ Kode tidak masuk",
        "⏳ <b>Kode belum muncul?</b>\n\n"
        "1. Pastikan di aplikasi kamu memilih kirim kode lewat <b>SMS</b> (bukan telepon atau WhatsApp).\n"
        "2. Tunggu <b>1–2 menit</b>. Jangan menekan kirim ulang berkali-kali.\n"
        "3. Kalau tetap tidak ada, tekan <b>Change Number</b> lalu coba nomor lain.\n"
        "4. Kode lama bisa dilihat lagi lewat <b>Cek OTP</b>.\n\n"
        "ℹ️ Tidak semua nomor dan negara menerima SMS dari semua aplikasi. Nomor <b>Indonesia</b> dan negara yang stoknya "
        "banyak biasanya lebih lancar. Kalau satu negara terus gagal, coba negara lain.",
        ["kode", "otp", "masuk", "muncul", "tidak ada", "ga ada", "gak ada", "belum", "nggak", "ngga", "kosong", "tidak dapat", "ga dapat",
         "gak dapat", "tidak muncul", "gamasuk", "ga masuk", "gak masuk", "tidak masuk", "lama"]),
    "tolak": (
        "🚫 Nomor ditolak",
        "🚫 <b>Nomor ditolak aplikasi?</b>\n\n"
        "Beberapa nomor sudah pernah dipakai atau tidak diterima oleh aplikasinya.\n"
        "• Tekan <b>🚫 Nomor bermasalah</b> di pesan nomor tersebut, atau <b>Change Number</b>.\n"
        "• Jangan memaksa memakai nomor yang sama berulang kali.\n"
        "• Ambil nomor dari negara lain jika satu negara sering ditolak.",
        ["ditolak", "tolak", "invalid", "tidak valid", "banned", "blokir", "terblokir", "bermasalah", "tidak bisa dipakai", "ga bisa dipakai",
         "tidak diterima", "error", "gagal"]),
    "tunggu": (
        "🕐 Muncul 'coba lagi nanti'",
        "🕐 <b>Muncul tulisan \"coba lagi dalam …\" atau \"tunggu 1 jam\"?</b>\n\n"
        "Itu batas waktu dari aplikasinya sendiri setelah kode diminta berulang kali. Bukan error dari bot.\n"
        "• Jangan minta kode berulang untuk nomor yang sama.\n"
        "• Tekan <b>Change Number</b> dan pakai nomor baru, lalu minta kode <b>sekali saja</b>.\n"
        "• Tunggu 1–2 menit sebelum menyimpulkan kode tidak masuk.",
        ["coba lagi", "tunggu", "tempo", "intentarlo", "try again", "menit lagi", "jam lagi", "limit", "dibatasi", "batas"]),
    "file": (
        "📁 Get File & sesi",
        "📁 <b>Get File</b>\n\n"
        "• Satu file berisi beberapa nomor sekaligus, dan kode OTP tetap muncul di bot selama <b>sesi</b> berjalan.\n"
        "• Pengguna biasa: sesi <b>60 menit</b>. Setelah sesi habis, file otomatis terhapus dan kode <b>tidak akan muncul lagi</b> di bot.\n"
        "• Mau lagi? Tekan <b>Get File</b> untuk mengambil file baru.\n"
        "• Nomor dari sesi yang sudah habis kembali ke stok bot.",
        ["file", "get file", "getfile", "sesi", "habis", "hilang", "terhapus", "dihapus", "expired", "kadaluarsa", "kedaluwarsa", "berapa nomor"]),
    "cek": (
        "🔍 Cek OTP",
        "🔍 <b>Cek OTP</b>\n\n"
        "Tekan <b>Cek OTP</b> di menu bawah untuk melihat kode yang sudah masuk untuk nomor-nomormu. "
        "Berguna kalau pesan kode terlewat atau kamu lupa kodenya.",
        ["cek otp", "cekotp", "lupa kode", "kode hilang", "lihat kode", "riwayat"]),
    "layanan": (
        "📲 WhatsApp, TikTok, Shopee, Telegram",
        "📲 <b>Layanan (WhatsApp, TikTok, Shopee, Telegram, dll)</b>\n\n"
        "• Pilih service yang sesuai aplikasinya saat Get Number.\n"
        "• Ketersediaan kode tergantung negara dan nomor. WhatsApp umumnya paling lancar, sedangkan layanan lain tidak selalu menerima SMS di semua negara.\n"
        "• Kalau satu layanan belum bisa, coba negara lain atau Change Number.\n"
        "• Di Get File Telegram/WhatsApp, nomor yang diberikan sudah disaring terdaftar.",
        ["tiktok", "shopee", "whatsapp", "wa", "telegram", "layanan", "service", "facebook", "instagram", "gojek", "negara", "terdaftar"]),
    "wachecker": (
        "📲 WA Checker (nomor WA saya)",
        "📲 <b>WA Checker</b>\n\n"
        "Hubungkan WhatsApp pribadimu ke bot supaya:\n"
        "• Bot tahu nomor mana yang <b>sudah terdaftar</b> di WhatsApp (ditandai warna di daftar nomor).\n"
        "• <b>Get File</b> bisa memberi nomor yang sudah disaring terdaftar.\n\n"
        "Tekan tombol di bawah untuk mulai menautkan atau membuka menunya.",
        ["wa checker", "wachecker", "cek nomor wa", "cek nomor whatsapp", "nomor saya terdaftar", "pairing wa", "tautkan whatsapp",
         "hubungkan whatsapp", "link whatsapp", "nomor wa saya", "scan qr", "kode pairing"]),
    "referral": (
        "🎁 Referral & Leaderboard",
        "🎁 <b>Referral & Leaderboard</b>\n\n"
        "• <b>Referral</b>: bagikan link milikmu. Orang baru yang menekan Start lewat link itu tercatat sebagai referralmu.\n"
        "• <b>Leaderboard</b>: peringkat pengguna dengan OTP masuk terbanyak. Reset tiap awal bulan (tanggal 1, pukul 00:00).\n"
        "Buka lewat tombol <b>🎁 Referral</b> atau <b>🏆 Leaderboard</b> di menu bawah.",
        ["referral", "referal", "ajak", "undang", "invite", "leaderboard", "peringkat", "ranking", "reset", "link saya"]),
}

ORDER = ["cara", "nokode", "tolak", "tunggu", "file", "cek", "layanan", "wachecker", "referral"]

MENU_TEXT = ("❓ <b>Pusat Bantuan</b>\n\nPilih topik di bawah, atau ketik pertanyaanmu "
             "(contoh: <i>kode tidak masuk</i>, <i>nomor ditolak</i>, <i>sesi habis</i>).")
FALLBACK = ("🤔 Aku belum paham pertanyaanmu. Coba pilih salah satu topik di bawah, "
            "atau ketik dengan kata lain (contoh: <i>kode tidak masuk</i>).")
CONTACT = "\n\nMasih bingung? Hubungi admin bot."


def _norm(t: str) -> str:
    return " " + re.sub(r"[^a-z0-9 ]", " ", t.lower()) + " "


def match(text: str):
    """Kode topik yang paling cocok dengan teks, atau None. Kata kunci yang lebih panjang dinilai lebih kuat."""
    t = re.sub(r"\s+", " ", _norm(text))
    best, best_score = None, 0
    for code, (_title, _ans, kws) in TOPICS.items():
        score = 0
        for kw in kws:
            k = re.sub(r"\s+", " ", kw.strip().lower())
            if not k:
                continue
            hit = (" " + k + " ") in t if (" " not in k and len(k) <= 4) else k in t
            if hit:
                score += 2 if " " in k else 1
        if score > best_score:
            best, best_score = code, score
    return best


def answer(code: str, admin: str = "") -> str:
    if admin:
        return TOPICS[code][1] + f"\n\nMasih bingung? Hubungi admin: @{admin}"
    return TOPICS[code][1] + CONTACT


def keyboard(current=None, btn=None, green=None, blue=None):
    """Tombol topik (2 per baris). btn() = pembuat tombol bot."""
    mk = btn or (lambda text, style=None, **kw: {"text": text, **kw})
    rows, row = [], []
    for code in ORDER:
        if code == current:
            continue
        row.append(mk(TOPICS[code][0], blue, callback_data=f"hp:{code}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return {"inline_keyboard": rows}
