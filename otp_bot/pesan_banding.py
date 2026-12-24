"""Fitur 📩 Pesan Banding: membuat teks banding untuk dikirim ke Tim Dukungan WhatsApp.

Dipakai oleh bot.py. Modul ini tidak mengirim apa pun sendiri.
"""

INSTRUKSI_BANDING = (
    "Silakan masukkan data dengan format:\n"
    "Nomor | Nama | Tipe HP\n\n"
    "Contoh:\n"
    "+628123456789 | Budi Santoso | Samsung A52"
)

FORMAT_SALAH_BANDING = (
    "❌ Format salah atau data belum lengkap.\n\n"
    "Gunakan format:\n"
    "+628xxx | Nama Lengkap | Merek/Model HP"
)


def buat_pesan_banding(text: str) -> str | None:
    """Ubah 'Nomor | Nama | Tipe HP' menjadi teks banding. None bila format salah."""
    data = (text or "").split("|")
    if len(data) != 3:
        return None
    nomor, nama, hp = [item.strip() for item in data]
    if not all([nomor, nama, hp]):
        return None
    return f"""Halo Tim Dukungan WhatsApp,

Saya pemilik nomor {nomor}. Saat ini saya tidak bisa masuk ke WhatsApp dan muncul pesan "Login tidak tersedia untuk saat ini".

Nomor ini adalah nomor pribadi saya dan saya gunakan untuk berkomunikasi dengan keluarga, teman, dan pekerjaan. Saya tidak merasa melanggar Ketentuan Layanan WhatsApp. Jika sebelumnya ada aktivitas yang dianggap tidak wajar, misalnya terlalu sering mencoba login, hal itu tidak disengaja.

Saya sudah memakai aplikasi WhatsApp resmi dari Play Store dan akan mematuhi Ketentuan Layanan WhatsApp.

Mohon kiranya akun saya ditinjau kembali dan akses login dipulihkan.

Terima kasih atas bantuannya.

Hormat saya,
Nama: {nama}
Nomor: {nomor}
HP: {hp}"""
