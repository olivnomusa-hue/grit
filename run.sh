#!/usr/bin/env bash
# end-to-end runner: Google login -> auto-generate wallet -> attach -> ATA -> gameplay
set -e

ACCOUNTS_FILE="${1:-accounts.txt}"

cd "$(dirname "$0")"

if [ ! -f "$ACCOUNTS_FILE" ]; then
    echo "[!] $ACCOUNTS_FILE not found — bikin file dengan format email:password per baris dulu."
    exit 1
fi

echo "[1/2] Login Google bulk dari $ACCOUNTS_FILE ..."
node login_google.js --bulk "$ACCOUNTS_FILE"

if [ ! -s tokens.txt ]; then
    echo "[!] tokens.txt kosong setelah login — semua akun gagal? Cek output di atas."
    exit 1
fi

echo
echo "[2/2] Lanjut ke ori.py — wallet.txt akan auto-generate kalau belum ada ..."
python3 ori.py
