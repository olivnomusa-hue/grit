# grit

Outlaw Putt Putt multi-akun runner: Google login → bikin Solana wallet baru → attach ke semua akun → main game (ATA pakai 1 pk shared di `wallet.txt`).

## Flow

1. **Google login** (`login_google.js`)
   - Login OAuth Outlaw Games pakai Playwright, capture `access_token` + `refresh_token`.
   - Per-akun file disimpan di `accounts/<email>.txt`.
   - Aggregate ke `tokens.txt` (format: 2 baris per akun = access + refresh) — dedupe by user `sub`, jadi re-login akun lama nimpa entry-nya.

2. **Wallet baru** (`ori.py`)
   - Kalau `wallet.txt` belum ada → otomatis generate 1 keypair Solana baru, simpan 64-byte secret (base58) ke `wallet.txt`. Header `# Address: ...` ditulis sebagai komentar buat referensi.
   - **1 pk saja** di `wallet.txt` — wallet ini di-attach ke semua akun **dan** dipakai buat ATA setup + per-session ATA sign.

3. **Attach + ATA + gameplay** (`ori.py`)
   - `attach_wallet` ke tiap akun (semua akun dapat alamat wallet yang sama).
   - `ensure_ata` 1x pakai akun pertama (ATA shared).
   - Loop putar tiap akun, main 1 sesi per putaran, sign ATA tx per sesi, complete.

## Setup

```bash
# Python deps
pip install pyjwt requests rich solders base58 playwright spl-token
playwright install chromium

# Node deps
npm install playwright
```

## Pakai

Sediakan `accounts.txt`:
```
user1@gmail.com:password1
user2@gmail.com:password2
```

Lalu:

```bash
./run.sh                    # pakai accounts.txt
./run.sh other_accounts.txt
```

Atau manual step-by-step:

```bash
node login_google.js --bulk accounts.txt   # populate tokens.txt
python3 ori.py                              # auto-gen wallet.txt, attach, main
```

Single login juga work:

```bash
node login_google.js email@gmail.com password
```

(token akan di-upsert ke `tokens.txt`, dedupe by user_id).

## File yang dihasilkan

| File | Isi |
|------|-----|
| `accounts/<email>.txt` | access + refresh per akun |
| `accounts/<email>.json` | full login response (debug) |
| `tokens.txt` | input ori.py (2 baris per akun) |
| `wallet.txt` | 1 pk Solana base58 (auto-generate kalau belum ada) |
| `all_tokens.json` | array akumulasi bulk login |
| `bulk_results.json` | summary sukses/gagal bulk |

## Catatan keamanan

`wallet.txt`, `tokens.txt`, `accounts/`, dan `all_tokens.json` berisi kredensial sensitif — jangan di-commit. `.gitignore` udah handle.

Kalau mau ganti wallet, hapus `wallet.txt` → run lagi, wallet baru auto-generate. Address baru otomatis di-attach ke semua akun di run berikutnya (overwrite attach lama).

## Env vars (opsional)

- `HEADLESS=1` — Chrome headless waktu login Google
- `CAPTCHA_PROVIDER` + `CAPTCHA_API_KEY` — pakai solver eksternal (2captcha / solvecaptcha / anticaptcha / capmonster / capsolver); default fallback ke Playwright
- `NO_COLOR=1` — disable rich color output
