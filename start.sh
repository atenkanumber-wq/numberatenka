#!/bin/sh
# Start WA Checker (Hybrid): service WhatsApp (Node) + bot Telegram (Python).
cd "$(dirname "$0")" || exit 1

echo "==> Menghentikan instance lama (node server.js, wa_service.js, bot.py)..."
pkill -f "node server.js" 2>/dev/null
pkill -f "node wa_service.js" 2>/dev/null
pkill -f "keeper.py" 2>/dev/null
pkill -f "bot.py" 2>/dev/null
sleep 2

echo "==> Memastikan dependency Node (qrcode)..."
npm install --no-audit --no-fund --fetch-retries=3 >/dev/null 2>&1

echo "==> Memastikan venv Python dan dependency..."
if [ ! -x venv/bin/python ]; then
    python3 -m venv venv
fi
venv/bin/pip install --retries 3 -r requirements.txt >/dev/null 2>&1

echo "==> Menjalankan WA service (Node, port 3000)..."
nohup node wa_service.js > wa_service.log 2>&1 &
sleep 2

echo "==> Menjalankan bot Telegram (Python)..."
nohup venv/bin/python keeper.py > bot.log 2>&1 &
sleep 5

echo
echo "==> Log WA service:"
cat wa_service.log
echo
echo "==> Log bot:"
cat bot.log
echo
echo "==> Proses:"
ps aux | grep -E "node wa_service.js|venv/bin/python bot.py" | grep -v grep
