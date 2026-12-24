# Pindah ke Python: Hybrid (Bot Python + WhatsApp Node)

## Tujuan
Tulis ulang bot Telegram dalam Python, sambil mempertahankan lapisan WhatsApp Baileys (Node) karena tidak ada padanan Python yang setara. Hasilnya: bot Python yang stabil, WhatsApp tetap andal.

## Tahapan

### 1. Service WhatsApp (Node) — `wa_service.js` (baru)
- Bungkus `wa.js` (WAChecker) menjadi HTTP service kecil di port 3000, tanpa dependency tambahan (pakai modul `http` bawaan Node).
- Endpoint:
  - `POST /connect` `{phone?, chatId}` → memicu koneksi/pairing.
  - `GET /status` → mengembalikan `{state, phone}`.
  - `POST /disconnect` → logout + hapus sesi.
  - `GET /events?since=<id>` → mengembalikan event baru (qr, pairing_code, connected, closed, logged_out, pairing_error).
- QR dirender di Node (pakai `qrcode`) jadi PNG base64, dikirim lewat event.

### 2. Bot Telegram (Python) — `bot.py` (baru)
- Pakai `python-telegram-bot` (polling).
- Menu `/start` sama seperti sekarang (WA Pairing, Cek Status, Disconnect, Bantuan).
- Alur pairing: minta nomor (62...) atau `skip` untuk QR; `POST /connect`; lalu polling `/events` tiap ~1.5s untuk kirim QR sebagai foto / kode pairing ke pengguna.

### 3. Dependency — `requirements.txt` (baru)
- `python-telegram-bot`, `requests`.

### 4. Menjalankan — update `start.sh`
- Start service Node (`node wa_service.js`) dan bot Python (`python bot.py`), dengan pembersihan instance lama agar tidak `409 Conflict`.

### 5. Dokumentasi — update `AGENTS.md`
- Catat cara menjalankan dua proses, port service, dan alur baru.

## Verifikasi
- `node --check wa_service.js` dan `python -m py_compile bot.py`.
- Jalankan `sh start.sh`, pastikan kedua proses hidup dan log bersih.
- Uji interaksi penuh (scan QR) tetap perlu kamu lakukan di Telegram dengan token asli.