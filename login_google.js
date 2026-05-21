/**
 * Outlaw Games - Google Login (Node.js + Playwright)
 * Pure JavaScript automation — handles full Google OAuth flow.
 *
 * Usage:
 *   node login_google.js                              # uses defaults
 *   node login_google.js email password               # single login
 *   node login_google.js --bulk accounts.txt          # bulk login
 *
 * Bulk file format (one account per line, email:password):
 *   user1@gmail.com:password1
 *   user2@gmail.com:password2
 */

const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const OUTLAW_AUTH = 'https://api.outlawgames.app/api/auth/google?callbackUrl=outlaw://&failCallbackUrl=outlaw://';
const CHROMIUM_PATH = 'C:\\Users\\poo\\AppData\\Local\\ms-playwright\\chromium-1223\\chrome-win64\\chrome.exe';
const HEADLESS = process.env.HEADLESS === '1';
const BASE_DIR = __dirname;
const TOKENS_DIR = path.join(BASE_DIR, 'accounts');
const TOKENS_FILE = path.join(BASE_DIR, 'tokens.txt');

// ── tokens.txt helpers (format: access\nrefresh\n per account, dikonsumsi ori.py) ──
function jwtSub(token) {
    try {
        const payload = JSON.parse(Buffer.from(token.split('.')[1], 'base64').toString());
        return payload.sub || '';
    } catch {
        return '';
    }
}

function loadTokensFile() {
    if (!fs.existsSync(TOKENS_FILE)) return [];
    const lines = fs.readFileSync(TOKENS_FILE, 'utf-8')
        .split('\n')
        .map((l) => l.trim())
        .filter((l) => l && !l.startsWith('#'));
    const pairs = [];
    for (let i = 0; i + 1 < lines.length; i += 2) {
        pairs.push({ accessToken: lines[i], refreshToken: lines[i + 1] });
    }
    return pairs;
}

function writeTokensFile(pairs) {
    const content = pairs.map((p) => `${p.accessToken}\n${p.refreshToken}`).join('\n') + '\n';
    fs.writeFileSync(TOKENS_FILE, content);
}

function upsertTokens(accessToken, refreshToken) {
    // dedupe by sub (user_id) — re-login akun lama menimpa, bukan duplikat
    const sub = jwtSub(accessToken);
    const pairs = loadTokensFile();
    let replaced = false;
    if (sub) {
        for (const p of pairs) {
            if (jwtSub(p.accessToken) === sub) {
                p.accessToken = accessToken;
                p.refreshToken = refreshToken;
                replaced = true;
                break;
            }
        }
    }
    if (!replaced) pairs.push({ accessToken, refreshToken });
    writeTokensFile(pairs);
    return { total: pairs.length, replaced };
}

// ── Helpers ──
function extractAuthData(url) {
    if (!url.includes('auth_data=')) return null;
    let decoded = decodeURIComponent(url);
    let authStr = decoded.split('auth_data=')[1];
    try {
        return JSON.parse(decodeURIComponent(authStr));
    } catch {
        try {
            return JSON.parse(authStr);
        } catch {
            return null;
        }
    }
}

function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
}

// ── Try clicking any "Continue/Lanjutkan/Allow" button on OAuth consent page ──
async function clickContinueIfPresent(page, log) {
    const candidates = [
        // English buttons
        'button:has-text("Continue")',
        'button:has-text("Allow")',
        'button:has-text("Confirm")',
        'button:has-text("Yes, continue")',
        'button:has-text("Sign in")',
        // Indonesian
        'button:has-text("Lanjutkan")',
        'button:has-text("Izinkan")',
        'button:has-text("Konfirmasi")',
        'button:has-text("Lanjut")',
        // Common selectors
        '#submit_approve_access',
        '#confirm',
        '[data-primary-action-label]',
        'div[role="button"]:has-text("Continue")',
        'div[role="button"]:has-text("Lanjutkan")',
    ];

    for (const sel of candidates) {
        try {
            const el = page.locator(sel).first();
            if (await el.count() > 0 && await el.isVisible({ timeout: 1000 }).catch(() => false)) {
                await el.click({ timeout: 3000 });
                log(`[+] Clicked: ${sel}`);
                return true;
            }
        } catch {}
    }
    return false;
}

// ── Single login ──
async function loginAccount(email, password, indexLabel = '') {
    const tag = indexLabel ? `[${indexLabel}] ` : '';
    const log = (msg) => console.log(`${tag}${msg}`);

    log(`\n[*] Login: ${email}`);

    const captured = {};
    let outlawError = null;

    const browser = await chromium.launch({
        headless: HEADLESS,
        executablePath: fs.existsSync(CHROMIUM_PATH) ? CHROMIUM_PATH : undefined,
        args: [
            '--disable-blink-features=AutomationControlled',
            '--no-sandbox',
            '--disable-features=IsolateOrigins,site-per-process',
        ],
    });

    const context = await browser.newContext({
        userAgent: 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Mobile Safari/537.36',
        viewport: { width: 412, height: 915 },
        locale: 'en-US',
    });

    await context.addInitScript(() => {
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
        Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
    });

    const page = await context.newPage();

    page.on('response', (response) => {
        const url = response.url();
        if (url.includes('outlawgames.app/api/auth/google/callback')) {
            const location = response.headers()['location'] || '';
            if (location.startsWith('outlaw://')) {
                if (location.includes('auth_data=')) {
                    const data = extractAuthData(location);
                    if (data) captured.data = data;
                } else if (location.includes('error=')) {
                    try {
                        outlawError = JSON.parse(decodeURIComponent(location.split('error=')[1]));
                    } catch {
                        outlawError = { errorMessage: location };
                    }
                }
            }
        }
    });

    page.on('request', (request) => {
        const u = request.url();
        if (u.startsWith('outlaw://')) {
            if (u.includes('auth_data=')) {
                const data = extractAuthData(u);
                if (data) captured.data = data;
            } else if (u.includes('error=')) {
                try {
                    outlawError = JSON.parse(decodeURIComponent(u.split('error=')[1]));
                } catch {}
            }
        }
    });

    try {
        // 1. Navigate
        log(`[~] Navigating to Outlaw OAuth...`);
        await page.goto(OUTLAW_AUTH, { waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => {});
        await sleep(3000);

        if (!page.url().includes('accounts.google.com')) {
            log(`[!] Not on Google login page!`);
            await browser.close();
            return { ok: false, error: 'not_on_google' };
        }

        // 2. Email
        log(`[~] Filling email...`);
        await page.locator('input[type="email"]').first().waitFor({ state: 'visible', timeout: 10000 });
        await page.locator('input[type="email"]').first().fill(email);
        await sleep(800);

        let nextBtn = page.locator('#identifierNext');
        if ((await nextBtn.count()) === 0) {
            nextBtn = page.locator('button:has-text("Next"), button:has-text("Berikutnya")');
        }
        await nextBtn.first().click();
        log(`[+] Email submitted`);
        await sleep(5000);

        // 3. Password
        log(`[~] Waiting for password field...`);
        try {
            await page.waitForSelector('input[type="password"]:visible', { timeout: 15000 });
        } catch {
            log(`[!] Password field timeout`);
            await page.screenshot({ path: path.join(BASE_DIR, `error_${email.replace('@','_')}.png`) });
            await browser.close();
            return { ok: false, error: 'no_password_field' };
        }

        await page.locator('input[type="password"]:visible').first().fill(password);
        log(`[+] Password filled`);
        await sleep(800);

        let pwdNext = page.locator('#passwordNext');
        if ((await pwdNext.count()) === 0) {
            pwdNext = page.locator('button:has-text("Next"), button:has-text("Berikutnya")');
        }
        await pwdNext.first().click();
        log(`[+] Password submitted`);

        // 4. Auto-handle OAuth consent / Continue page
        log(`\n[~] Waiting for OAuth flow (60s, auto-click consent)...`);
        for (let i = 0; i < 60; i++) {
            await sleep(1000);
            if (captured.data || outlawError) break;

            // Try to click any consent button
            await clickContinueIfPresent(page, log);

            if (i % 5 === 0) {
                const cur = page.url();
                log(`[>] ${i}s | ${cur.substring(0, 80)}`);

                // Detect challenges
                try {
                    const text = (await page.locator('body').innerText()).toLowerCase();
                    if (text.includes('verify it') || text.includes('verify your') || text.includes('2-step') || text.includes('captcha')) {
                        log(`[!] Google verification challenge — please solve in browser`);
                    }
                } catch {}
            }
        }

        await sleep(2000);
    } catch (e) {
        log(`[!] Error: ${e.message}`);
    }

    await browser.close();

    if (outlawError) {
        log(`[!] Outlaw API rejected: ${JSON.stringify(outlawError)}`);
        return { ok: false, error: 'outlaw_rejected', outlawError, email };
    }

    if (!captured.data) {
        log(`[!] No tokens captured`);
        return { ok: false, error: 'no_tokens', email };
    }

    const data = captured.data;
    const access = data.accessToken || '';
    const refresh = data.refreshToken || '';

    log(`[+] LOGIN SUCCESS!`);
    log(`[+] User: ${data.userName} | ID: ${data._id} | Ref: ${data.referralCode}`);

    // Save per-account
    if (!fs.existsSync(TOKENS_DIR)) fs.mkdirSync(TOKENS_DIR, { recursive: true });
    const safeName = email.replace(/[^a-zA-Z0-9]/g, '_');
    fs.writeFileSync(path.join(TOKENS_DIR, `${safeName}.txt`), `${access}\n${refresh}\n`);
    fs.writeFileSync(path.join(TOKENS_DIR, `${safeName}.json`), JSON.stringify({
        timestamp: new Date().toISOString(),
        email,
        raw: data,
    }, null, 2));

    // Aggregate ke tokens.txt buat dikonsumsi ori.py (dedupe by user sub)
    const upsert = upsertTokens(access, refresh);
    log(`[+] tokens.txt updated (${upsert.replaced ? 'replaced existing' : 'appended new'}, total=${upsert.total})`);

    return { ok: true, email, user: data, access, refresh };
}

// ── Bulk login ──
async function bulkLogin(filePath) {
    if (!fs.existsSync(filePath)) {
        console.log(`[!] File not found: ${filePath}`);
        process.exit(1);
    }

    const content = fs.readFileSync(filePath, 'utf-8');
    const lines = content.split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));

    console.log(`\n╔══════════════════════════════════════════════╗`);
    console.log(`║  Outlaw Games - Bulk Login                   ║`);
    console.log(`╚══════════════════════════════════════════════╝`);
    console.log(`\n[*] Loaded ${lines.length} accounts from ${filePath}`);
    console.log(`[*] Headless mode: ${HEADLESS ? 'ON' : 'OFF'}\n`);

    const results = { success: [], failed: [] };
    const summaryFile = path.join(BASE_DIR, 'bulk_results.json');
    const tokensAggregate = [];

    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const idx = i + 1;
        const sepIdx = line.indexOf(':');
        if (sepIdx < 0) {
            console.log(`[${idx}/${lines.length}] [!] Invalid line: ${line}`);
            results.failed.push({ line, error: 'invalid_format' });
            continue;
        }

        const email = line.substring(0, sepIdx).trim();
        const password = line.substring(sepIdx + 1).trim();

        console.log(`\n──────────────────────────────────────────────`);
        console.log(`[${idx}/${lines.length}] Processing: ${email}`);
        console.log(`──────────────────────────────────────────────`);

        try {
            const result = await loginAccount(email, password, `${idx}/${lines.length}`);
            if (result.ok) {
                results.success.push({
                    email: result.email,
                    user: result.user.userName,
                    userId: result.user._id,
                    referral: result.user.referralCode,
                });
                tokensAggregate.push({
                    email: result.email,
                    accessToken: result.access,
                    refreshToken: result.refresh,
                });
                console.log(`[${idx}/${lines.length}] ✓ Success`);
            } else {
                results.failed.push({ email, error: result.error, details: result.outlawError });
                console.log(`[${idx}/${lines.length}] ✗ Failed: ${result.error}`);
            }
        } catch (e) {
            console.log(`[${idx}/${lines.length}] ✗ Crash: ${e.message}`);
            results.failed.push({ email, error: 'crash', message: e.message });
        }

        // Save progress after each account
        fs.writeFileSync(summaryFile, JSON.stringify(results, null, 2));
        fs.writeFileSync(path.join(BASE_DIR, 'all_tokens.json'), JSON.stringify(tokensAggregate, null, 2));

        // Small delay between accounts to avoid rate limiting
        if (i < lines.length - 1) {
            console.log(`[~] Waiting 5s before next account...`);
            await sleep(5000);
        }
    }

    // Final summary
    console.log(`\n╔══════════════════════════════════════════════╗`);
    console.log(`║  BULK LOGIN COMPLETE                         ║`);
    console.log(`╚══════════════════════════════════════════════╝`);
    console.log(`[+] Success: ${results.success.length}/${lines.length}`);
    console.log(`[!] Failed:  ${results.failed.length}/${lines.length}`);
    console.log(`\n[+] Results saved to: ${summaryFile}`);
    console.log(`[+] All tokens saved to: all_tokens.json`);
    console.log(`[+] Per-account tokens in: ${TOKENS_DIR}/`);
    console.log(`[+] tokens.txt (for ori.py): ${TOKENS_FILE}`);

    if (results.failed.length > 0) {
        console.log(`\n[!] Failed accounts:`);
        results.failed.forEach((f) => {
            console.log(`    - ${f.email || f.line}: ${f.error}`);
        });
    }
}

// ── Main ──
(async () => {
    const args = process.argv.slice(2);

    if (args[0] === '--bulk') {
        const file = args[1] || 'accounts.txt';
        await bulkLogin(file);
    } else {
        // Single login
        const email = args[0] || 'kalababans6@gmail.com';
        const password = args[1] || 'loop0101';
        const result = await loginAccount(email, password);

        if (result.ok) {
            console.log(`\n[+] ═══════════════════════════════════════`);
            console.log(`[+] LOGIN SUCCESS`);
            console.log(`[+] ═══════════════════════════════════════`);
            console.log(`[+] ACCESS:  ${result.access}`);
            console.log(`[+] REFRESH: ${result.refresh}`);
            console.log(`[+] Saved to accounts/${result.email.replace(/[^a-zA-Z0-9]/g, '_')}.txt`);
            console.log(`[+] Aggregated to tokens.txt (input ori.py)`);
        } else {
            console.log(`\n[!] Login failed: ${result.error}`);
            if (result.outlawError) console.log(JSON.stringify(result.outlawError, null, 2));
        }
    }
})();
