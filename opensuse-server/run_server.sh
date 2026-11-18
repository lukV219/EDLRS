#!/usr/bin/env bash
# run_server.sh - Starts the openSUSE AIoT Emergency Host Server
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=========================================================="
echo " Starting openSUSE AIoT Emergency Host Server"
echo "=========================================================="

# Check if Python 3 is installed
if ! command -v python3 &> /dev/null; then
    echo "[-] Python 3 not found. Please install via: sudo zypper install python3"
    exit 1
fi

# Set up virtual environment if needed
VENV_DIR="$SCRIPT_DIR/venv"
if [ ! -d "$VENV_DIR" ]; then
    echo "[*] Creating Python virtual environment in $VENV_DIR..."
    python3 -m venv "$VENV_DIR"
    echo "[*] Installing dependencies..."
    "$VENV_DIR/bin/pip" install --upgrade pip
    "$VENV_DIR/bin/pip" install -r requirements.txt
fi

# Activate venv and run server
source "$VENV_DIR/bin/activate"

echo "[*] Starting FastAPI Host Server on 0.0.0.0:8000..."
echo "[*] Admin Web Dashboard: http://localhost:8000"
echo "[*] Press Ctrl+C to terminate."
echo "----------------------------------------------------------"

exec python3 server.py
