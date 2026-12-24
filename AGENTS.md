# Project Notes — WA Checker (Telegram bot)

## Menjalankan
- Gunakan `sh start.sh` (membersihkan instance lama, pastikan versi benar, lalu start).
- Jangan jalankan `node server.js` langsung lebih dari sekali — Telegram hanya mengizinkan satu polling per token (error `409 Conflict`).

## Arsitektur Hybrid (Python + Node)
- Bot Telegram sekarang Python (`bot.py`, pakai `python-telegram-bot` 22.x) di venv `venv/`.
- Lapisan WhatsApp tetap Node: `wa_service.js` membungkus `wa.js` (Baileys) menjadi HTTP service di `127.0.0.1:3000` (endpoint `/connect`, `/status`, `/disconnect`, `/events`). QR dirender jadi PNG base64 di Node.
- `bot.py` memanggil service via HTTP dan polling `/events` tiap ~1.5s.
- Jalankan dengan `sh start.sh` (start `node wa_service.js` + `venv/bin/python bot.py`; membersihkan instance lama agar tidak `409 Conflict`).
- Dependency Python ada di `requirements.txt`; install ke venv: `venv/bin/pip install -r requirements.txt`.
