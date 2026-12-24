# Bot Nomor OTP (Telegram) — Zenex Network

Alur: **Get Number → pilih Service → pilih Negara → 5 nomor → tunggu OTP**.

## Jalankan
```bash
pip install -r requirements.txt
cp .env.example .env     # isi BOT_TOKEN (@BotFather) dan ZENEX_API_KEY
python bot.py
```
Jalankan di server/VPS Anda (backend), jangan di tempat publik; API key Zenex bersifat rahasia.
Untuk mencoba tampilan tanpa Zenex: `PROVIDER=mock` (nomor & OTP palsu).

## Pemetaan ke API Zenex v4.0
| Fitur bot | Endpoint Zenex |
|---|---|
| Daftar service & negara (stok = jumlah `hits`) | `GET /v1/active-ranges` (cache 2 menit) |
| Ambil nomor (5× panggilan) | `POST /v1/getnum` dengan `range` terbaik (berbobot `hits`) |
| OTP masuk / resend OTP | `GET /v1/numsuccess/info` — 1× panggilan tiap 4 dtk untuk **semua** sesi; kode `_1`, `_2` menimpa kode lama |
| Live Traffic | `GET /api/v1/global-broadcast` (feed publik, nomor disensor) |

Catatan:
- Negara diturunkan dari prefix range lewat `countries.py`; prefix tak dikenal tampil sebagai `+NNN`.
- Kode OTP diambil otomatis dari isi SMS (mis. `123-456` → `123456`).
- Zenex tidak punya endpoint cancel, dan dokumentasinya meminta nomor tidak dibatalkan dini —
  jadi "Change Number" hanya berhenti memantau nomor lama dan meminta nomor baru.
- Hasil `numsuccess/info` mencakup seluruh akun; bot hanya mencocokkan nomor milik sesi aktif.

## Fitur bot
Menu 📱 Get Number · 📁 Get File · 🔍 Cek OTP · 🚦 Live Traffic; tap nomor/OTP = salin;
SALIN ALL NUMBER; Change Number / Change Country; Cari Negara; tombol Link Group (OTP_GROUP_URL); 🚫 Nomor bermasalah (laporkan nomor tanpa OTP → diganti & dihindari BAD_NUMBER_HOURS jam);
sesi 30 menit; pesan di-edit otomatis; `ALLOWED_USER_IDS` untuk membatasi pengguna.

## Siaran OTP ke grup
Setiap OTP yang masuk ke bot otomatis diposting juga ke grup OTP, seperti di grup SenkuOtp:
```
🇲🇦 MA | 📱 +2127🚀0828 #AR
[ 574-207 ]              ← tap = salin kode
[ Number ]  [ Diskusi ]  ← link ke bot & grup diskusi
```
- Nomor **selalu disamarkan** (digit tengah → 🚀); nomor lengkap tidak pernah dikirim ke grup.
- Tag bahasa (#AR/#FR/#EN/#ID/…) ditebak dari isi SMS.
- Resend OTP diposting lagi; OTP yang sama tidak pernah diposting dua kali.
- Antrean per grup + jeda `GROUP_POST_INTERVAL` (2 dtk per grup, grup dikirim bersamaan) agar aman dari rate limit Telegram (±20 pesan/menit per grup).
- Jika grup gagal (bot bukan admin dll.), bot tetap jalan normal dan hanya mencatat peringatan di log.

Cara mengaktifkan:
1. Tambahkan bot sebagai **admin** di grup/channel OTP (izin: kirim pesan).
2. Isi `.env`: `OTP_GROUP_IDS` (ID `-100…` atau `@username`; pisah koma bila lebih dari satu grup),
   `DISCUSSION_URL` (link grup diskusi), opsional `OTP_GROUP_URL`.
3. Restart bot. Cara dapat ID grup: forward pesan dari grup ke @getidsbot, atau pakai `@username` bila grup publik.

## Wajib join grup (force join)
Isi `FORCE_JOIN` di `.env` (format di `.env.example`). Pengguna yang belum join melihat tombol
**JOIN …** + **Refresh**; semua menu dan tombol bot terkunci sampai verifikasi lolos.
- Bot **harus admin** di setiap grup/channel (syarat Telegram agar `getChatMember` bekerja).
  Saat start, bot menulis peringatan di log bila belum admin / ID salah.
- Bila pengecekan gagal (bot bukan admin), pengguna tetap diblokir (fail-closed), bukan lolos.
- Hasil "sudah join" di-cache 60 dtk; tombol Refresh selalu cek ulang langsung.
- Link tombol JOIN: URL di config → @username publik → link undangan buatan bot (butuh izin undang).

## Get File (paket nomor)
Tombol **Get File** menampilkan tabel paket (LAYANAN · NEGARA · KODE) dari range Zenex yang paling aktif,
lengkap dengan tombol per paket. Tekan satu paket → bot mengambil `FILE_NUMBERS_PER_FILE` nomor lewat `getnum`
(di thread terpisah, tidak memblokir pengguna lain) dan mengirim file `.txt`.
- OTP untuk nomor di file tetap dipantau: diposting ke grup OTP dan bisa dicek lewat **Cek OTP** (sesi 30 menit).
- Hanya layanan tertentu: isi `FILE_SERVICES=whatsapp` (atau `whatsapp,telegram`); kosong = semua layanan.
- **Biaya:** 1 nomor = 1 panggilan API. Atur `FILE_NUMBERS_PER_FILE`, `FILE_COOLDOWN`, dan batasi pengguna dengan `ALLOWED_USER_IDS`.
- Tombol **📜 Riwayat 24 jam** = ekspor nomor + OTP yang pernah Anda ambil.
- `bot.db` lama otomatis dimigrasi (kolom jenis sesi), tidak perlu dihapus.

## Menambah negara & nomor
- Daftar negara berasal dari `active-ranges` Zenex (hanya range yang sedang aktif). Negara lain ditambahkan manual lewat
  `EXTRA_RANGES=whatsapp:62812XXX;whatsapp:49151XXX;whatsapp:5917XXX` (layanan:awalan+XXX). Negara manual tampil di bawah
  negara aktif tanpa angka stok. Zenex yang memutuskan range itu tersedia atau tidak; bila ditolak, pengguna melihat pesan error Zenex,
  dan nomor yang didapat belum tentu menerima OTP.
- `NUMBERS_PER_REQUEST` (maks 30) = nomor per Get Number; `FILE_NUMBERS_PER_FILE` = nomor per file Get File.
  Tiap nomor = 1 panggilan `getnum` (biaya!).
- `COUNTRIES_SHOWN` (maks 40) = jumlah negara di daftar; sisanya lewat **Cari Negara**. `FILE_PACKAGES` = jumlah paket Get File.

## Live Traffic
Tombol **Live Traffic** menampilkan peringkat negara berdasarkan jumlah OTP **sejak awal jam ini** (jumlah SMS + persen),
otomatis mulai dari nol tiap pergantian jam. Setiap OTP yang masuk lewat bot langsung terhitung.
Dengan `TRAFFIC_HOURLY=1`, bot juga memposting ringkasan **jam yang baru selesai** ke grup OTP (`OTP_GROUP_IDS`) pada menit ke-`TRAFFIC_POST_MINUTE`
(default :05), lengkap dengan rentang jam. Jam tanpa OTP dilewati, dan penanda di database mencegah postingan ganda setelah restart.
`TRAFFIC_RESET=daily` membuat Live Traffic akumulasi sejak 00:00 (reset tengah malam) tetapi tetap diposting tiap jam; posting pukul 00.xx berisi rekap penuh hari kemarin (00:00 – 24:00). `TRAFFIC_EVERY_HOURS=2` memosting tiap 2 jam (jam genap) alih-alih tiap jam. `TRAFFIC_POST_IDS` menentukan tujuan (mis. grup OTP + grup diskusi). `TRAFFIC_HOURLY_USERS=1` mengirim ringkasan jam yang sama ke chat pribadi semua pengguna bot.
`TRAFFIC_SOURCE=bot` (default) = hanya OTP di bot Anda; `TRAFFIC_SOURCE=network` = feed publik seluruh jaringan Zenex.

## iVAS SMS (provider kedua)
iVAS memakai model **stok nomor**: API-nya hanya membaca akun (`/numbers`, `/messages`), tidak ada "minta nomor".
1. Di portal iVAS: **Testing → Test numbers → Add numbers from this range** (tiap klik menambah ±100 nomor ke **My numbers**).
2. Portal → **Developer API** → buat key (hanya tampil sekali) → `IVAS_API_KEY=` di `.env`.
3. `PROVIDER=ivas,zenex` (urutan = prioritas; nomor iVAS dipakai dulu).
Stok yang tampil adalah jumlah nomor bebas yang sungguhan ada di akun. Nomor dikunci per pengguna, lalu "didinginkan"
`IVAS_REUSE_COOLDOWN` detik sebelum dipakai orang lain; SMS lama pengguna sebelumnya diabaikan. Batas iVAS 10 permintaan/menit
untuk seluruh akun, jadi `IVAS_MIN_GAP` jangan diturunkan. Nomor iVAS tidak terikat layanan: ia tampil di layanan `IVAS_SERVICES`
(default `whatsapp`) dan OTP tiba hanya bila layanan itu memang mengirim SMS ke nomor tersebut, jadi tes dulu dengan satu nomor.

## NEW STOCK ADD
Saat jumlah nomor iVAS di akun bertambah (Add numbers di portal), bot memposting ke `STOCK_ANNOUNCE_IDS` (grup OTP dan/atau channel):
`NEW STOCK ADD 💥 / 🇲🇱 | 📱 WHATSAPP 1.0K NUM / 💲 | RATE PER OTP 0` + tombol hijau "Getnumber WHATSAPP". Angka = jumlah nomor yang BARU ditambah.
Pengecekan pertama hanya mencatat (tanpa pengumuman). Dengan `STOCK_ANNOUNCE_USERS=1` pengumuman juga dikirim ke chat pribadi semua pengguna bot (tombol membuka daftar negara layanan itu; yang memblokir bot ditandai otomatis). Aktifkan dengan `STOCK_ANNOUNCE=1`; bot wajib admin dan boleh memposting di channel.

## Penjaga kualitas negara (GUARD)
Bot menilai tiap layanan+negara dari hasil nyata: sesi Get Number yang sudah berakhir dan menerima minimal 1 OTP dianggap berhasil.
Bila ≥`GUARD_MIN_SESSIONS` sesi (default 8, dalam `GUARD_WINDOW_HOURS` jam) dan tingkat sukses <`GUARD_MIN_RATE` (default 10%),
negara itu disembunyikan dari daftar negara, Cari Negara dan Get File selama `GUARD_HIDE_MINUTES`, lalu dicoba lagi otomatis.
Sesi file dan sesi yang masih aktif tidak dihitung. Admin (`ADMIN_IDS`) dapat notifikasi, `/guard` = status, `/guard buka ID` = buka manual.
Catatan: sesi tanpa OTP juga bisa karena pengguna tidak meminta SMS, jadi ambang sengaja dibuat konservatif.

## OTP susulan / kirim ulang
Nomor tetap aktif sampai sesi berakhir, jadi SMS berikutnya tetap diterima. Tiap SMS punya tanda pengenal sendiri, sehingga kode BARU maupun
kode SAMA yang dikirim ulang dianggap OTP baru: pesan sesi diperbarui, grup OTP dapat postingan lagi, dan (`OTP_NOTIFY=1`) pengguna
dapat pesan bernotifikasi "OTP baru (kode ke-N)" dengan tombol salin. Sesi Get File tidak mengirim notifikasi per nomor.

## Diagnosa admin (/diag)
Dari akun di `ADMIN_IDS`, kirim `/diag` ke bot: waktu server, sesi aktif, nomor yang menunggu OTP, OTP masuk 1 jam/24 jam, antrean grup,
dan kesehatan tiap provider (cek terakhir, error beruntun, serta **umur SMS terbaru di akun provider**). Bila SMS terbaru di akun sudah lama
padahal pengguna meminta kode, SMS tidak sampai ke provider (masalah layanan/nomor), bukan bot.

## Struktur
`bot.py` (handler & watcher) · `groupfeed.py` (siaran ke grup) · `gate.py` (wajib join) · `providers.py` (Mock + Zenex + gabungan) · `ivas.py` (iVAS) · `countries.py` (prefix→negara) ·
`db.py` (SQLite) · `tgapi.py` (client Bot API) · `config.py` · `tests/`

## Uji
```bash
python tests/test_zenex.py            # provider + bot vs. server Zenex palsu
python tests/test_groupfeed.py        # siaran OTP ke grup
python tests/test_gate.py             # wajib join grup
python tests/test_getfile.py          # Get File paket
python tests/test_traffic.py          # Live Traffic
python tests/test_ivas.py             # iVAS + provider gabungan
python tests/test_stock.py            # pengumuman NEW STOCK ADD
python tests/test_guard.py            # penjaga kualitas negara
python tests/test_resend.py           # OTP susulan / kirim ulang
python tests/test_diag.py             # perintah /diag
PROVIDER=mock python tests/e2e_fake_telegram.py   # alur lengkap vs. Telegram palsu
```
Gunakan hanya sesuai ketentuan Zenex dan layanan tujuan (mis. verifikasi akun milik sendiri, QA, bisnis resmi).
