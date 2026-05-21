from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt as pyjwt
import requests
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel

API = "https://api.outieputt.com"
AUTH_API = "https://api.outlawgames.app"
ORIGIN = "https://app.outieputt.com"
SITE_KEY = "6Ldq2lQsAAAAAHHpQj1NbC1oGK419Tpa1XsSZfIW"
UA = (
    "Mozilla/5.0 (Linux; Android 9; PHM110 Build/PQ3B.190801.04221524; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/124.0.6367.82 Mobile Safari/537.36"
)
PACKAGE = "com.outlawgame.android"
TOKENS_FILE = Path("tokens.txt")
WALLET_FILE = Path("wallet.txt")
ENV_FILE = Path(".env")
MINT = "7df5p5aoW787CqUWGU2cwtdmtjd5Eiy3oJTbSpeRjupx"
SOLANA_RPC = "https://api.mainnet-beta.solana.com"

ACTION_LEVEL_COMPLETE = "complete_level_game"
ACTION_SESSION_COMPLETE = "complete_solo_game"

WC_PROJECT_ID = "aab1d0e25520fc48929d178f22e8331f"
WC_CHAIN_ID = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
WC_SDK_VERSION = "react-solana-1.8.19"

# safe-but-fast retry policy untuk request HTTP transient (timeout / 5xx / 429)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_HTTP_RETRIES = 5
RETRY_BASE = 1.0
RETRY_CAP = 15.0

_no_color = bool(os.environ.get("NO_COLOR", ""))
console = Console(no_color=_no_color, highlight=not _no_color)
logging.basicConfig(
    level="INFO",
    format="%(message)s",
    datefmt="[%H:%M:%S]",
    handlers=[RichHandler(
        console=console,
        show_path=False,
        markup=not _no_color,
        rich_tracebacks=not _no_color,
        tracebacks_show_locals=False,
    )],
)
log = logging.getLogger("outieputt")


def _strip_markup(text: str) -> str:
    """Strip Rich markup tags like [bold], [cyan], [/], [dim]...[/] from text."""
    import re
    return re.sub(r'\[/?[a-z_ ]*\]', '', text)


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def load_tokens(path: Path) -> tuple[str, str]:
    if not path.exists():
        raise SystemExit(f"missing {path}: line1=access_token, line2=refresh_token")
    lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    if len(lines) < 2:
        raise SystemExit(f"{path} needs two lines: access_token then refresh_token")
    return lines[0], lines[1]


def load_all_tokens(path: Path) -> list[tuple[str, str]]:
    """Load semua akun dari tokens.txt. Setiap 2 baris = 1 akun."""
    if not path.exists():
        raise SystemExit(f"missing {path}: setiap 2 baris = access_token + refresh_token")
    lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    if len(lines) < 2 or len(lines) % 2 != 0:
        raise SystemExit(f"{path} harus berisi pasangan baris (access_token + refresh_token) per akun")
    pairs = []
    for i in range(0, len(lines), 2):
        pairs.append((lines[i], lines[i + 1]))
    return pairs


def load_keypair(path: Path, required: bool = False):
    if not path.exists():
        if required:
            raise SystemExit(f"missing {path}: wallet keypair required (connect wallet dulu sebelum main)")
        return None
    try:
        import base58
        from solders.keypair import Keypair
    except Exception:
        log.warning("solders / base58 not installed; on-chain features disabled")
        return None
    # filter komentar + baris kosong, ambil baris pertama yang non-empty
    candidates = [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not candidates:
        if required:
            raise SystemExit(f"{path} kosong / hanya komentar — wallet keypair required")
        return None
    raw = candidates[0]
    try:
        if raw.startswith("["):
            import json
            data = bytes(json.loads(raw))
        elif all(c in "0123456789abcdefABCDEF" for c in raw):
            data = bytes.fromhex(raw)
        else:
            data = base58.b58decode(raw)
        return Keypair.from_bytes(data) if len(data) == 64 else Keypair.from_seed(data)
    except Exception as e:
        log.warning(f"wallet.txt parse failed: {e}")
        return None


def generate_new_wallet(path: Path):
    """Generate Solana keypair baru, simpan 64-byte secret (base58) ke wallet.txt.
    Cuma 1 pk yang ditulis — wallet ini di-attach ke semua akun & dipakai buat ATA."""
    try:
        import base58
        from solders.keypair import Keypair
    except Exception as e:
        raise SystemExit(f"solders/base58 wajib buat generate wallet baru: {e}")
    kp = Keypair()
    pub = str(kp.pubkey())
    secret_b58 = base58.b58encode(bytes(kp)).decode()
    header = (
        "# Solana wallet auto-generated by ori.py — JANGAN share private key ini!\n"
        f"# Address: {pub}\n"
    )
    path.write_text(header + secret_b58 + "\n")
    log.info("[green]new Solana wallet generated[/]")
    log.info(f"  address: [yellow]{pub}[/]")
    log.info(f"  secret saved to: [dim]{path}[/] (base58, 64-byte)")
    return kp


def jwt_exp(token: str) -> int:
    try:
        payload = pyjwt.decode(token, options={"verify_signature": False})
        return int(payload.get("exp", 0))
    except Exception:
        return 0


def jwt_sub(token: str) -> str:
    try:
        payload = pyjwt.decode(token, options={"verify_signature": False})
        return str(payload.get("sub", ""))
    except Exception:
        return ""


def fetch_public_ip() -> str:
    try:
        r = requests.get("https://api.ipify.org/?format=json", timeout=10)
        return r.json().get("ip", "")
    except Exception:
        return ""


def jitter(a: float, b: float) -> float:
    return random.uniform(a, b)


class CaptchaSolver:
    name = "base"

    def solve(self, action: str) -> str:
        raise NotImplementedError


class TwoCaptchaSolver(CaptchaSolver):
    base = "https://2captcha.com"

    def __init__(self, name: str, api_key: str, base: str) -> None:
        self.name = name
        self.api_key = api_key
        self.base = base

    def solve(self, action: str) -> str:
        params = {
            "key": self.api_key,
            "method": "userrecaptcha",
            "version": "v3",
            "googlekey": SITE_KEY,
            "pageurl": ORIGIN,
            "action": action,
            "min_score": "0.3",
            "json": "1",
        }
        r = requests.get(f"{self.base}/in.php", params=params, timeout=30)
        d = r.json()
        if d.get("status") != 1:
            raise RuntimeError(f"{self.name} submit failed: {d}")
        rid = d["request"]
        for _ in range(48):
            time.sleep(5)
            r = requests.get(f"{self.base}/res.php", params={"key": self.api_key, "action": "get", "id": rid, "json": 1}, timeout=30)
            d = r.json()
            if d.get("status") == 1:
                return d["request"]
            if d.get("request") != "CAPCHA_NOT_READY":
                raise RuntimeError(f"{self.name} poll failed: {d}")
        raise RuntimeError(f"{self.name} timeout")


class JsonApiSolver(CaptchaSolver):
    def __init__(self, name: str, api_key: str, base: str) -> None:
        self.name = name
        self.api_key = api_key
        self.base = base

    def solve(self, action: str) -> str:
        task = {
            "type": "RecaptchaV3TaskProxyless",
            "websiteURL": ORIGIN,
            "websiteKey": SITE_KEY,
            "pageAction": action,
            "minScore": 0.3,
        }
        r = requests.post(f"{self.base}/createTask", json={"clientKey": self.api_key, "task": task}, timeout=30)
        d = r.json()
        if d.get("errorId"):
            raise RuntimeError(f"{self.name} createTask: {d}")
        tid = d["taskId"]
        for _ in range(60):
            time.sleep(3)
            r = requests.post(f"{self.base}/getTaskResult", json={"clientKey": self.api_key, "taskId": tid}, timeout=30)
            d = r.json()
            if d.get("errorId"):
                raise RuntimeError(f"{self.name} getTaskResult: {d}")
            if d.get("status") == "ready":
                return d["solution"]["gRecaptchaResponse"]
        raise RuntimeError(f"{self.name} timeout")


class PlaywrightSolver(CaptchaSolver):
    name = "playwright"

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def solve(self, action: str) -> str:
        from playwright.sync_api import sync_playwright
        with self._lock:
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
                ctx = b.new_context(user_agent=UA, viewport={"width": 360, "height": 640})
                page = ctx.new_page()
                page.goto(ORIGIN + "/", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                token = page.evaluate(
                    """async ([k, action]) => new Promise(r => {
                        const ready = grecaptcha.enterprise ? grecaptcha.enterprise.ready : grecaptcha.ready;
                        const exec = grecaptcha.enterprise ? grecaptcha.enterprise.execute : grecaptcha.execute;
                        ready(async () => r(await exec(k, {action})));
                    })""",
                    [SITE_KEY, action],
                )
                b.close()
                return token


def make_solver() -> CaptchaSolver:
    provider = os.environ.get("CAPTCHA_PROVIDER", "").strip().lower()
    api_key = os.environ.get("CAPTCHA_API_KEY", "").strip()
    if provider and api_key:
        if provider == "2captcha":
            return TwoCaptchaSolver("2captcha", api_key, "https://2captcha.com")
        if provider == "solvecaptcha":
            return TwoCaptchaSolver("solvecaptcha", api_key, "https://api.solvecaptcha.com")
        if provider == "anticaptcha":
            return JsonApiSolver("anticaptcha", api_key, "https://api.anti-captcha.com")
        if provider == "capmonster":
            return JsonApiSolver("capmonster", api_key, "https://api.capmonster.cloud")
        if provider == "capsolver":
            return JsonApiSolver("capsolver", api_key, "https://api.capsolver.com")
        log.warning(f"unknown CAPTCHA_PROVIDER=[red]{provider}[/], using playwright")
    return PlaywrightSolver()


# Global list untuk track semua akun tokens (untuk save kembali ke file)
_all_tokens: list["Tokens"] = []


def save_all_tokens(path: Path) -> None:
    """Save semua akun tokens kembali ke file."""
    lines = []
    for t in _all_tokens:
        lines.append(t.access)
        lines.append(t.refresh)
    path.write_text("\n".join(lines) + "\n")


@dataclass
class Tokens:
    access: str
    refresh: str
    index: int = 0

    def save(self, path: Path) -> None:
        _all_tokens[self.index] = self
        save_all_tokens(path)


async def connect_wallet(wallet_address: str, session: requests.Session, kp=None) -> bool:
    """Simulate WalletConnect wallet connection flow sebelum main game."""
    log.info(f"connecting wallet [yellow]{wallet_address}[/]...")

    wc_headers = {
        "User-Agent": UA,
        "Origin": ORIGIN,
        "Referer": ORIGIN + "/",
        "Accept": "*/*",
        "X-Requested-With": PACKAGE,
        "Accept-Language": "en,en-US;q=0.9",
        "Connection": "keep-alive",
    }

    # Step 1: Fetch WalletConnect verify public-key
    try:
        r = await asyncio.to_thread(
            session.get,
            "https://verify.walletconnect.org/v2/public-key",
            headers=wc_headers,
            timeout=15,
        )
        if r.status_code == 200:
            log.info("  verify public-key OK")
        else:
            log.warning(f"  verify public-key: {r.status_code}")
    except Exception as e:
        log.warning(f"  verify public-key failed: {e}")

    # Step 2: Fetch attestation from verify service
    try:
        att_id = hashlib.sha256(f"{wallet_address}:{time.time()}".encode()).hexdigest()
        dec_id = hashlib.sha256(f"{att_id}:{wallet_address}".encode()).hexdigest()
        att_params = {
            "projectId": WC_PROJECT_ID,
            "origin": ORIGIN,
            "id": att_id,
            "decryptedId": dec_id,
        }
        att_headers = {
            **wc_headers,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Sec-Fetch-Dest": "iframe",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "cross-site",
            "Upgrade-Insecure-Requests": "1",
        }
        r = await asyncio.to_thread(
            session.get,
            "https://verify.walletconnect.org/v3/attestation",
            params=att_params,
            headers=att_headers,
            timeout=15,
        )
        if r.status_code == 200:
            log.info("  attestation verified")
        else:
            log.warning(f"  attestation: {r.status_code}")
    except Exception as e:
        log.warning(f"  attestation failed: {e}")

    # Step 3: Check wallet balance via WalletConnect RPC
    try:
        rpc_url = (
            f"https://rpc.walletconnect.org/v1/"
            f"?chainId={WC_CHAIN_ID}&projectId={WC_PROJECT_ID}"
        )
        rpc_body = {
            "method": "getBalance",
            "jsonrpc": "2.0",
            "params": [wallet_address, {"commitment": "confirmed"}],
            "id": str(uuid.uuid4()),
        }
        rpc_headers = {
            **wc_headers,
            "Content-Type": "application/json",
            "solana-client": "js/1.0.0-maintenance",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "cross-site",
        }
        r = await asyncio.to_thread(
            session.post, rpc_url, headers=rpc_headers, json=rpc_body, timeout=15,
        )
        if r.status_code == 200:
            bal = r.json().get("result", {}).get("value", 0)
            log.info(f"  balance: [green]{bal / 1e9:.4f} SOL[/] ({bal} lamports)")
        else:
            log.warning(f"  RPC getBalance: {r.status_code}")
    except Exception as e:
        log.warning(f"  RPC getBalance failed: {e}")

    # Step 4: Send CONNECT_SUCCESS pulse event
    try:
        pulse_url = (
            f"https://pulse.walletconnect.org/batch"
            f"?projectId={WC_PROJECT_ID}&st=appkit&sv={WC_SDK_VERSION}"
        )
        pulse_body = [
            {
                "eventId": str(uuid.uuid4()),
                "url": ORIGIN + "/",
                "domain": "app.outieputt.com",
                "timestamp": int(time.time() * 1000),
                "props": {
                    "type": "track",
                    "event": "CONNECT_SUCCESS",
                    "address": wallet_address,
                    "properties": {
                        "method": "mobile",
                        "name": "Outlaw Wallet",
                        "view": "ConnectingWalletConnect",
                        "walletRank": 5400,
                        "caipNetworkId": WC_CHAIN_ID,
                    },
                },
            }
        ]
        pulse_headers = {
            **wc_headers,
            "Content-Type": "text/plain;charset=UTF-8",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "cross-site",
        }
        r = await asyncio.to_thread(
            session.post, pulse_url, headers=pulse_headers, json=pulse_body, timeout=15,
        )
        if r.status_code in (200, 202):
            log.info("  [green]CONNECT_SUCCESS[/] pulse sent")
        else:
            log.warning(f"  pulse: {r.status_code}")
    except Exception as e:
        log.warning(f"  pulse failed: {e}")

    # Step 5: Sign message with wallet keypair (prove ownership)
    if kp is not None:
        try:
            import base58
            nonce = f"outieputt-connect:{wallet_address}:{int(time.time())}"
            sig = kp.sign_message(nonce.encode())
            sig_b58 = base58.b58encode(bytes(sig)).decode()
            log.info(f"  [green]wallet signed[/] nonce=[dim]{nonce[:40]}...[/]")
            log.info(f"  sig=[dim]{sig_b58[:20]}...[/]")
        except Exception as e:
            log.warning(f"  wallet sign failed: {e}")
    else:
        log.warning("  no keypair — skipping sign")

    log.info(f"[green]wallet connected & signed[/] [dim]{wallet_address}[/]")
    return True


class OutieAPI:
    def __init__(self, tokens: Tokens, ip: str, solver: CaptchaSolver) -> None:
        self.tokens = tokens
        self.ip = ip
        self.solver = solver
        self.user_id = jwt_sub(tokens.access)
        self.session = requests.Session()

    def _headers(self, turnstile: str | None = None, recaptcha: str | None = None) -> dict[str, str]:
        h = {
            "User-Agent": UA,
            "Origin": ORIGIN,
            "Referer": ORIGIN + "/",
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.tokens.access}",
            "X-Requested-With": PACKAGE,
        }
        if self.ip:
            h["X-Turnstile-Remote-Ip"] = self.ip
        if turnstile is not None:
            h["X-Turnstile-Token"] = turnstile
        if recaptcha is not None:
            h["X-RecaptchaV3-Token"] = recaptcha
        return h

    async def _request(self, method: str, url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None, json_body: Any | None = None) -> requests.Response:
        await self._maybe_refresh()
        h = dict(headers) if headers else self._headers()
        refreshed = False
        last_exc: Exception | None = None
        r: requests.Response | None = None
        short_url = url.split("?", 1)[0]
        for attempt in range(MAX_HTTP_RETRIES):
            try:
                r = await asyncio.to_thread(
                    self.session.request, method, url,
                    headers=h, params=params, json=json_body, timeout=30,
                )
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ) as e:
                last_exc = e
                delay = min(RETRY_CAP, RETRY_BASE * (2 ** attempt)) + random.uniform(0, 0.5)
                log.warning(
                    f"{method} {short_url} {type(e).__name__}; retry "
                    f"{attempt + 1}/{MAX_HTTP_RETRIES} in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
                continue
            if r.status_code == 401 and not refreshed:
                log.warning("401 received, refreshing token")
                await self._refresh()
                h["Authorization"] = f"Bearer {self.tokens.access}"
                refreshed = True
                continue
            if r.status_code in RETRYABLE_STATUS:
                last_exc = None
                delay = min(RETRY_CAP, RETRY_BASE * (2 ** attempt)) + random.uniform(0, 0.5)
                log.warning(
                    f"{method} {short_url} -> {r.status_code}; retry "
                    f"{attempt + 1}/{MAX_HTTP_RETRIES} in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
                continue
            return r
        if r is not None:
            log.error(
                f"{method} {short_url} giving up after {MAX_HTTP_RETRIES} retries -> {r.status_code}"
            )
            return r
        assert last_exc is not None
        raise last_exc

    async def _maybe_refresh(self) -> None:
        exp = jwt_exp(self.tokens.access)
        if exp - 30 > int(time.time()):
            return
        await self._refresh()

    async def _refresh(self) -> None:
        log.info("refreshing access token")
        last_exc: Exception | None = None
        r: requests.Response | None = None
        for attempt in range(MAX_HTTP_RETRIES):
            try:
                r = await asyncio.to_thread(
                    self.session.post,
                    f"{API}/api/user/refresh-token",
                    params={"refresh_token": self.tokens.refresh},
                    headers=self._headers(),
                    timeout=30,
                )
            except (
                requests.Timeout,
                requests.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ) as e:
                last_exc = e
                r = None
                delay = min(RETRY_CAP, RETRY_BASE * (2 ** attempt)) + random.uniform(0, 0.5)
                log.warning(
                    f"refresh-token {type(e).__name__}; retry "
                    f"{attempt + 1}/{MAX_HTTP_RETRIES} in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
                continue
            if r.status_code in RETRYABLE_STATUS:
                delay = min(RETRY_CAP, RETRY_BASE * (2 ** attempt)) + random.uniform(0, 0.5)
                log.warning(
                    f"refresh-token -> {r.status_code}; retry "
                    f"{attempt + 1}/{MAX_HTTP_RETRIES} in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
                continue
            break
        if r is None:
            raise last_exc or RuntimeError("refresh failed without response")
        if r.status_code != 200:
            raise RuntimeError(f"refresh failed {r.status_code}: {r.text[:200]}")
        d = r.json()
        access = d.get("access_token") or d.get("accessToken")
        refresh = d.get("refresh_token") or d.get("refreshToken") or self.tokens.refresh
        if not access:
            raise RuntimeError(f"refresh response missing access_token: {d}")
        self.tokens = Tokens(access=access, refresh=refresh, index=self.tokens.index)
        self.tokens.save(TOKENS_FILE)
        self.user_id = jwt_sub(access)
        log.info("token refreshed")

    async def profile(self) -> dict[str, Any]:
        r = await self._request("GET", f"{API}/api/user/profile")
        r.raise_for_status()
        return r.json()

    async def active_session(self) -> dict[str, Any] | None:
        r = await self._request("GET", f"{API}/api/solo/session/active")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    async def create_session(self) -> dict[str, Any]:
        r = await self._request(
            "POST",
            f"{API}/api/solo/session",
            params={"user_id": self.user_id},
            headers=self._headers(turnstile="token"),
            json_body={},
        )
        r.raise_for_status()
        return r.json()

    async def cancel_session(self, sid: int) -> None:
        r = await self._request("POST", f"{API}/api/solo/session/{sid}/cancel", json_body={})
        if r.status_code not in (200, 204, 404):
            log.warning(f"cancel {sid}: {r.status_code} {r.text[:120]}")

    async def level(self, lid: int) -> dict[str, Any]:
        r = await self._request("GET", f"{API}/api/solo/level/{lid}")
        r.raise_for_status()
        return r.json()

    async def hit(self, sid: int, lid: int, x: float, y: float) -> dict[str, Any]:
        body = {"strokes": 1, "game_state": {"ballPos": {"x": x, "y": y}}}
        r = await self._request("POST", f"{API}/api/solo/session/{sid}/level/{lid}/hit", json_body=body)
        if r.status_code >= 400:
            raise RuntimeError(f"hit {sid}/{lid} {r.status_code}: {r.text[:200]}")
        return r.json() if r.text else {}

    async def complete_level(self, sid: int, lid: int) -> dict[str, Any]:
        tok = await asyncio.to_thread(self.solver.solve, ACTION_LEVEL_COMPLETE)
        r = await self._request(
            "POST",
            f"{API}/api/solo/session/{sid}/level/{lid}/complete",
            headers=self._headers(turnstile=tok),
            json_body={},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"complete level {r.status_code}: {r.text[:200]}")
        return r.json() if r.text else {}

    async def complete_session(self, sid: int) -> dict[str, Any]:
        tok = await asyncio.to_thread(self.solver.solve, ACTION_SESSION_COMPLETE)
        r = await self._request(
            "POST",
            f"{API}/api/solo/session/{sid}/complete",
            headers=self._headers(turnstile="turnstileToken", recaptcha=tok),
            json_body={},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"complete session {r.status_code}: {r.text[:200]}")
        return r.json() if r.text else {}

    async def create_ata(self) -> str:
        r = await self._request("POST", f"{API}/api/user/create-ata-account", json_body={})
        if r.status_code == 400 and "already queued" in r.text:
            return "queued"
        if r.status_code >= 400:
            raise RuntimeError(f"create-ata {r.status_code}: {r.text[:200]}")
        return r.json()["data"]["serializedTransaction"]

    async def submit_ata(self, signed_b64: str) -> dict[str, Any]:
        r = await self._request(
            "POST",
            f"{API}/api/user/submit-ata-account",
            json_body={"signed_transaction": signed_b64},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"submit-ata {r.status_code}: {r.text[:200]}")
        return r.json() if r.text else {}

    async def attach_wallet(self, solana_wallet: str, evm_wallet: str = "") -> bool:
        """Register/link wallet address ke akun game via outlawgames.app API."""
        await self._maybe_refresh()
        headers = {
            "Authorization": f"Bearer {self.tokens.access}",
            "Content-Type": "application/json;charset=UTF-8",
            "Accept-Encoding": "gzip",
            "User-Agent": "okhttp/5.1.0",
            "Connection": "Keep-Alive",
            "Host": "api.outlawgames.app",
        }
        body = {"solanaWallet": solana_wallet}
        if evm_wallet:
            body["evmWallet"] = evm_wallet
        try:
            r = await asyncio.to_thread(
                self.session.patch,
                f"{AUTH_API}/api/auth/wallets/attach",
                headers=headers,
                json=body,
                timeout=15,
            )
            if r.status_code == 200:
                d = r.json()
                if d.get("success"):
                    log.info(f"  [green]wallet attached[/] {d.get('message', 'ok')}")
                    return True
                else:
                    log.warning(f"  attach wallet response: {d}")
                    return False
            else:
                log.warning(f"  attach wallet {r.status_code}: {r.text[:200]}")
                return False
        except Exception as e:
            log.warning(f"  attach wallet failed: {e}")
            return False


def find_hole(level: dict[str, Any]) -> dict[str, float] | None:
    for el in level.get("level_json", []) or []:
        if el.get("type") == "hole":
            return {"x": float(el["x"]), "y": float(el["y"]), "w": float(el["width"]), "h": float(el["height"])}
    return None


def random_outside(hole: dict[str, float] | None) -> tuple[float, float]:
    for _ in range(20):
        x = random.uniform(40, 320)
        y = random.uniform(180, 720)
        if hole and hole["x"] - 20 <= x <= hole["x"] + hole["w"] + 20 and hole["y"] - 20 <= y <= hole["y"] + hole["h"] + 20:
            continue
        return x, y
    return random.uniform(40, 320), random.uniform(180, 720)


def random_in_hole(hole: dict[str, float]) -> tuple[float, float]:
    cx = hole["x"] + hole["w"] / 2
    cy = hole["y"] + hole["h"] / 2
    return cx + random.uniform(-2, 2), cy + random.uniform(-2, 2)


async def play_level(api: OutieAPI, sid: int, lid: int, mode: str) -> dict[str, Any]:
    """Play a single level. Solve captcha fresh for each level to avoid expiry."""
    level = await api.level(lid)
    hole = find_hole(level)
    par = max(2, int(level.get("count_hit") or 2))
    name = level.get("name", "?")
    if mode == "hole":
        strokes = 1
    elif mode == "two":
        strokes = 2
    elif mode.isdigit():
        strokes = max(1, int(mode))
    else:
        strokes = par
    log.info(f"level {lid} {name} par={par} strokes={strokes}")

    # Start captcha solve at beginning of level (runs in parallel with strokes)
    captcha_task = asyncio.create_task(
        asyncio.to_thread(api.solver.solve, ACTION_LEVEL_COMPLETE)
    )

    for i in range(strokes):
        is_last = (i == strokes - 1)
        if not is_last or not hole:
            x, y = random_outside(hole)
        else:
            x, y = random_in_hole(hole)

        await api.hit(sid, lid, x, y)
        log.info(f"  stroke {i+1}/{strokes} -> ({x:.1f},{y:.1f})")
        if not is_last:
            await asyncio.sleep(jitter(0.1, 0.25))

    # Wait for captcha with retry on timeout
    tok = None
    for _retry in range(3):
        try:
            tok = await captcha_task
            break
        except Exception as e:
            log.warning(f"  captcha attempt {_retry+1}/3 failed: {e}")
            if _retry < 2:
                captcha_task = asyncio.create_task(
                    asyncio.to_thread(api.solver.solve, ACTION_LEVEL_COMPLETE)
                )
                await asyncio.sleep(jitter(1, 3))
    if not tok:
        raise RuntimeError(f"captcha failed after 3 retries for level {lid}")

    r = await api._request(
        "POST",
        f"{API}/api/solo/session/{sid}/level/{lid}/complete",
        headers=api._headers(turnstile=tok),
        json_body={},
    )
    if r.status_code >= 400:
        raise RuntimeError(f"complete level {r.status_code}: {r.text[:200]}")
    res = r.json() if r.text else {}
    earned = res.get("earned_tokens_for_level") or res.get("award") or 0
    total = res.get("total_earned_tokens", 0)
    log.info(f"  +{earned} level done (session total {total})")
    return res


def pick_mode() -> str:
    console.print("[bold]Pilih mode strokes[/]")
    console.print("  [cyan]1[/] hole-in-one (1 stroke/level)  [dim]— cepat, kadang reject validasi[/]")
    console.print("  [cyan]2[/] two-stroke (2 stroke/level)  [dim]— cepat, biasanya lolos[/]")
    console.print("  [cyan]3[/] par-strokes (sesuai par, 2-3)  [dim]— paling aman[/]")
    console.print("  [cyan]4[/] custom (input angka)")
    raw = console.input("[bold yellow]> [/]").strip() or "3"
    if raw == "1":
        return "hole"
    if raw == "2":
        return "two"
    if raw == "3":
        return "par"
    if raw == "4":
        n = console.input("[bold yellow]strokes per level (1-5): [/]").strip()
        return n if n.isdigit() else "par"
    return "par"


async def get_fresh_session(api: OutieAPI) -> dict[str, Any]:
    """Selalu buat session baru supaya mulai dari hole 1 berurutan."""
    sess = await api.active_session()
    if sess:
        sid = sess.get("id", "?")
        done = int(sess.get("completed_levels", 0) or 0)
        total = int(sess.get("level_count", 0) or 0)
        log.warning(f"cancelling existing session [cyan]{sid}[/] ({done}/{total}) — mulai baru dari hole 1")
        await api.cancel_session(int(sess["id"]))
    sess = await api.create_session()
    return sess


async def run_session(api: OutieAPI, mode: str, kp=None) -> None:
    sess = await get_fresh_session(api)
    sid = sess["id"]
    lid = sess.get("current_level_id") or sess.get("level_id")
    total_levels = sess.get("level_count", "?")
    completed = sess.get("completed_levels", 0)
    log.info(f"session {sid} start ({completed}/{total_levels})")

    levels_played = 0
    while lid:
        res = await play_level(api, sid, lid, mode)
        lid = res.get("next_level_id")
        levels_played += 1
        if lid:
            await asyncio.sleep(jitter(0.15, 0.35))

    # Sign + submit ATA transaction SEBELUM session complete
    # Ini yang bikin token masuk on-chain
    await sign_submit_ata_for_session(api, kp)

    # Complete session with fresh captcha
    try:
        tok = await asyncio.to_thread(api.solver.solve, ACTION_SESSION_COMPLETE)
        r = await api._request(
            "POST",
            f"{API}/api/solo/session/{sid}/complete",
            headers=api._headers(turnstile="turnstileToken", recaptcha=tok),
            json_body={},
        )
        if r.status_code >= 400:
            raise RuntimeError(f"complete session {r.status_code}: {r.text[:200]}")
        final = r.json() if r.text else {}
        award = final.get("award") or final.get("earned_tokens") or 0
        log.info(f"session done award={award} ({levels_played} levels)")
    except Exception as e:
        log.error(f"complete failed, cancelling session: {e}")
        await api.cancel_session(sid)


async def ensure_ata(api: OutieAPI, kp) -> None:
    if kp is None:
        log.info("[dim]no wallet.txt — skipping ATA setup[/]")
        return
    try:
        import base64, base58
        from solders.transaction import Transaction
        from solders.pubkey import Pubkey
    except Exception:
        log.warning("solders not installed; skipping ATA setup")
        return
    owner = str(kp.pubkey())
    ata = onchain_ata(owner, MINT)
    if onchain_ata_exists(ata):
        log.info(f"[green]ATA exists[/] [dim]{ata}[/]")
        return
    log.info(f"creating ATA for [yellow]{owner}[/]")
    for attempt in range(15):
        ser = await api.create_ata()
        if ser == "queued":
            log.info(f"  queue busy, retry {attempt+1}/15 in 15s")
            await asyncio.sleep(15)
            continue
        raw = base64.b64decode(ser)
        tx = Transaction.from_bytes(raw)
        slot = list(tx.message.account_keys).index(kp.pubkey())
        sig = kp.sign_message(bytes(tx.message))
        sigs = list(tx.signatures)
        sigs[slot] = sig
        signed = Transaction.populate(tx.message, sigs)
        signed_b64 = base64.b64encode(bytes(signed)).decode()
        res = await api.submit_ata(signed_b64)
        log.info(f"[green]ATA created[/] {res.get('message','ok')}")
        return
    log.warning("ATA setup gave up after 15 attempts")


async def sign_submit_ata_for_session(api: OutieAPI, kp) -> bool:
    """Sign + submit ATA transaction sebelum session complete.
    Ini yang bikin token award masuk on-chain ke ATA.
    Dipanggil setiap sesi selesai (bukan cuma 1x di awal)."""
    if kp is None:
        return False
    try:
        import base64
        from solders.transaction import Transaction
    except Exception:
        log.warning("solders not installed; skip ATA sign")
        return False
    try:
        ser = await api.create_ata()
        if ser == "queued":
            log.info("  ATA queue busy — skip sign this session")
            return False
        raw = base64.b64decode(ser)
        tx = Transaction.from_bytes(raw)
        slot = list(tx.message.account_keys).index(kp.pubkey())
        sig = kp.sign_message(bytes(tx.message))
        sigs = list(tx.signatures)
        sigs[slot] = sig
        signed = Transaction.populate(tx.message, sigs)
        signed_b64 = base64.b64encode(bytes(signed)).decode()
        res = await api.submit_ata(signed_b64)
        log.info(f"  [green]ATA signed & submitted[/] {res.get('message','ok')}")
        return True
    except Exception as e:
        log.warning(f"  ATA sign/submit failed: {e}")
        return False


def onchain_ata(owner: str, mint: str) -> str:
    try:
        from spl.token.instructions import get_associated_token_address
        from solders.pubkey import Pubkey
        return str(get_associated_token_address(Pubkey.from_string(owner), Pubkey.from_string(mint)))
    except Exception:
        return ""


def onchain_ata_exists(ata: str) -> bool:
    if not ata:
        return False
    try:
        r = requests.post(SOLANA_RPC, json={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": [ata, {"encoding": "base64"}]}, timeout=15)
        return r.json().get("result", {}).get("value") is not None
    except Exception:
        return False


def onchain_token_balance(ata: str) -> str:
    if not ata:
        return "-"
    try:
        r = requests.post(SOLANA_RPC, json={"jsonrpc": "2.0", "id": 1, "method": "getTokenAccountBalance", "params": [ata]}, timeout=15)
        d = r.json().get("result", {}).get("value")
        if d:
            return d.get("uiAmountString", "0")
        return "0"
    except Exception:
        return "?"


async def loop_all_accounts(
    accounts: list[tuple[Tokens, str]],
    mode: str,
    ip: str,
    solver: CaptchaSolver,
    kp=None,
) -> None:
    """Loop semua akun terus-menerus. 1 ATA shared, tiap akun main 1 sesi per putaran."""
    ata = onchain_ata(str(kp.pubkey()), MINT) if kp else ""
    last_bals: dict[int, int] = {}
    round_count = 0
    while True:
        round_count += 1
        log.info(f"[bold]== Putaran #{round_count} ({len(accounts)} akun) ==[/]")
        for idx, (tokens, user_id) in enumerate(accounts):
            label = f"[cyan]akun {idx+1}/{len(accounts)}[/] ({user_id[:12]}...)"
            log.info(f"{label} mulai sesi")
            api = OutieAPI(tokens=tokens, ip=ip, solver=solver)
            try:
                await run_session(api, mode, kp=kp)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log.error(f"{label} session error: {e}")
                try:
                    stale = await api.active_session()
                    if stale:
                        await api.cancel_session(int(stale["id"]))
                except Exception:
                    pass
                await asyncio.sleep(jitter(2, 4))
                continue
            # Cek balance setiap sesi selesai
            try:
                prof = await api.profile()
                bal = int(prof.get("balance") or 0)
                won = prof.get("total_tokens_won", "?")
                prev = last_bals.get(idx)
                delta = bal - prev if prev is not None else 0
                sign = "+" if delta >= 0 else ""
                chain = await asyncio.to_thread(onchain_token_balance, ata) if ata else "-"
                log.info(f"{label} done — balance={bal} ({sign}{delta}) onchain={chain} won={won}")
                last_bals[idx] = bal
            except Exception:
                log.info(f"{label} done")
            if idx < len(accounts) - 1:
                await asyncio.sleep(jitter(2, 4))
        wait = jitter(3, 6)
        log.info(f"putaran #{round_count} selesai, next in {wait:.1f}s")
        await asyncio.sleep(wait)


async def main() -> None:
    global _all_tokens
    load_env(ENV_FILE)

    # Load semua akun
    token_pairs = load_all_tokens(TOKENS_FILE)
    ip = fetch_public_ip()
    solver = make_solver()

    # Build Tokens list
    accounts: list[tuple[Tokens, str]] = []
    _all_tokens = []
    for idx, (access, refresh) in enumerate(token_pairs):
        t = Tokens(access=access, refresh=refresh, index=idx)
        _all_tokens.append(t)
        uid = jwt_sub(access)
        accounts.append((t, uid))

    console.print(
        Panel.fit(
            f"[bold]Outlaw Putt Putt[/]   multi-account runner\n"
            f"akun: [yellow]{len(accounts)}[/]\n"
            f"solver: [magenta]{solver.name}[/]   ip: [dim]{ip or '?'}[/]",
            border_style="green",
        )
    )
    for idx, (t, uid) in enumerate(accounts):
        log.info(f"  akun {idx+1}: [yellow]{uid}[/]")

    # Load wallet — atau auto-generate 1 wallet Solana baru kalau wallet.txt belum ada.
    # 1 wallet shared: di-attach ke semua akun, dipakai juga buat ATA (1 pk saja di wallet.txt).
    if not WALLET_FILE.exists():
        log.info("[bold]== Generate New Wallet ==[/]")
        log.info("[dim]wallet.txt belum ada — bikin Solana wallet baru buat semua akun[/]")
        kp = generate_new_wallet(WALLET_FILE)
    else:
        kp = load_keypair(WALLET_FILE, required=True)
    if not kp:
        log.error("wallet load/generate failed — cek wallet.txt")
        sys.exit(1)
    wallet_addr = str(kp.pubkey())
    log.info(f"wallet [yellow]{wallet_addr}[/]")

    # --- Wallet Connection 1x ---
    log.info("[bold]== Wallet Connect ==[/]")
    first_api = OutieAPI(tokens=accounts[0][0], ip=ip, solver=solver)
    connected = await connect_wallet(wallet_addr, first_api.session, kp)
    if not connected:
        log.error("wallet connection failed — tidak bisa lanjut main")
        sys.exit(1)

    # --- Attach Wallet ke semua akun ---
    log.info("[bold]== Attach Wallet ==[/]")
    for idx, (t, uid) in enumerate(accounts):
        api = OutieAPI(tokens=t, ip=ip, solver=solver)
        log.info(f"  akun {idx+1}/{len(accounts)} ({uid[:12]}...) attaching wallet...")
        await api.attach_wallet(wallet_addr)

    # --- ATA Setup 1x ---
    log.info("[bold]== ATA Setup ==[/]")
    await ensure_ata(first_api, kp)

    # Cek profile semua akun
    for idx, (t, uid) in enumerate(accounts):
        try:
            api = OutieAPI(tokens=t, ip=ip, solver=solver)
            prof = await api.profile()
            log.info(f"  akun {idx+1} [bold]{prof.get('username','?')}[/] balance=[green]{prof.get('balance',0)}[/]")
        except Exception as e:
            log.warning(f"  akun {idx+1} profile failed: {e}")

    mode = pick_mode()
    log.info(f"mode = [magenta]{mode}[/]")
    await loop_all_accounts(accounts, mode, ip, solver, kp)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("[dim]stopped[/]")