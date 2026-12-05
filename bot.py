import time
import re
import sys
import os
import base64
import urllib.parse
import requests
from datetime import datetime
from patchright.sync_api import sync_playwright, TimeoutError

# --- CONFIGURATION (PULLED FROM GITHUB SECRETS) ---
GITHUB_TOKEN = os.environ.get('GH_PAT')
CENTRAL_REPO = os.environ.get('CENTRAL_REPO')
WEBHOOK_URL = os.environ.get('DISCORD_WEBHOOK')

# --- Selectors ---
USERNAME_SELECTOR = "input.username, input[autocomplete='username'], input[placeholder='Username'], input[name='user']"
PASSWORD_SELECTOR = "input.password, input[autocomplete='current-password'], input[type='password'], input[name='password']"
LOGIN_BUTTON_SELECTOR = ".login-button, button[type='submit'], #login"
SERVER_SELECTOR = ".servercard, .server-body, a[href*='/servers/']"
START_BUTTON_SELECTOR = "button#start, #start, .server-start"
STOP_BUTTON_SELECTOR = "button#stop, #stop"
CONFIRM_BUTTON_SELECTOR = "button#confirm, #confirm, .btn-confirm"
STATUS_LABEL_SELECTOR = "span.statuslabel-label, .statuslabel-label"
QUEUE_TIME_SELECTOR = "div.server-status-label-left.queue-time, .queue-time"
LOG_URL = "https://aternos.org/log/"
LOG_CONTENT_SELECTOR = "div.page-content.page-log, .page-log, .log-body"

# --- Credentials (PULLED FROM GITHUB SECRETS) ---
USERNAME = os.environ.get('ATERNOS_USER')
PASSWORD = os.environ.get('ATERNOS_PASS')

# Headers
HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json"
}


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


CF_CHALLENGE_WAIT_SECONDS = 75
CF_FRAME_MARKERS = ("challenges.cloudflare.com", "/cdn-cgi/challenge-platform")


def save_debug_artifacts(page, tag):
    """Saves a screenshot and the page HTML so failures are diagnosable."""
    try:
        os.makedirs("artifacts", exist_ok=True)
        page.screenshot(path=f"artifacts/{tag}.png", full_page=True, timeout=15000)
    except Exception as e:
        log(f"Could not save screenshot ({tag}): {e}")
    try:
        os.makedirs("artifacts", exist_ok=True)
        with open(f"artifacts/{tag}.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        log(f"Saved debug dump: artifacts/{tag}.png / artifacts/{tag}.html")
    except Exception as e:
        log(f"Could not save HTML dump ({tag}): {e}")


def page_title(page):
    try:
        return (page.title() or "").strip()
    except Exception:
        return ""


def is_cloudflare_challenge(page):
    """Detects a Cloudflare interstitial (managed challenge / Turnstile)."""
    title = page_title(page).lower()
    if "just a moment" in title or "attention required" in title or "security verification" in title:
        return True

    try:
        if page.locator("#challenge-form, #challenge-stage, #cf-wrapper, #challenge-running").count() > 0:
            return True
    except Exception:
        pass

    try:
        for frame in page.frames:
            url = frame.url or ""
            if any(marker in url for marker in CF_FRAME_MARKERS):
                return True
    except Exception:
        pass

    return False


def _click_turnstile_widget(page):
    """
    Clicks the Turnstile checkbox. Synthetic JS clicks are ignored by
    Turnstile (untrusted events), so this uses real mouse input on the widget
    iframe and locator clicks inside the challenge frame.
    """
    clicked = False

    boxes = []
    for selector in (
        "iframe[src*='challenges.cloudflare.com']",
        "iframe[id^='cf-chl-widget']",
        "iframe[title*='Cloudflare']",
    ):
        try:
            loc = page.locator(selector)
            for i in range(min(loc.count(), 3)):
                box = loc.nth(i).bounding_box()
                if box and box["width"] > 20 and box["height"] > 20:
                    boxes.append(box)
        except Exception:
            continue

    for box in boxes:
        try:
            x = box["x"] + min(30.0, box["width"] / 2)
            y = box["y"] + box["height"] / 2
            page.mouse.move(x - 60, y - 25, steps=12)
            page.wait_for_timeout(120)
            page.mouse.move(x, y, steps=10)
            page.wait_for_timeout(120)
            page.mouse.click(x, y, delay=90)
            clicked = True
        except Exception:
            continue

    try:
        frames = page.frames
    except Exception:
        frames = []

    for frame in frames:
        url = frame.url or ""
        if not any(marker in url for marker in CF_FRAME_MARKERS):
            continue
        for selector in ("input[type='checkbox']", "[role='checkbox']", "input", "label", "body"):
            try:
                loc = frame.locator(selector)
                if loc.count() == 0:
                    continue
                target = loc.first
                if target.is_visible():
                    target.click(timeout=2000)
                    clicked = True
                    break
            except Exception:
                continue

    try:
        label = page.get_by_text(re.compile("verify you are human|verifying", re.I)).first
        if label.count() > 0 and label.is_visible():
            box = label.bounding_box()
            if box:
                page.mouse.click(box["x"] - 22, box["y"] + box["height"] / 2, delay=90)
                clicked = True
    except Exception:
        pass

    return clicked


def solve_cloudflare_challenge(page, max_wait=CF_CHALLENGE_WAIT_SECONDS, label="page"):
    """Waits out (and tries to complete) a Cloudflare challenge."""
    if not is_cloudflare_challenge(page):
        return False

    log(f"Cloudflare challenge detected on {label} ({page.url})")

    deadline = time.time() + max_wait
    round_no = 0
    while time.time() < deadline:
        if not is_cloudflare_challenge(page):
            log("Cloudflare challenge passed")
            return True

        round_no += 1
        if _click_turnstile_widget(page):
            log(f"Clicked Turnstile widget (round {round_no})")

        for _ in range(7):
            try:
                page.wait_for_timeout(1000)
                if not is_cloudflare_challenge(page):
                    log("Cloudflare challenge passed")
                    return True
            except Exception:
                break

    if is_cloudflare_challenge(page):
        log(f"Cloudflare challenge on {label} did not clear within {max_wait}s")
        return False

    log("Cloudflare challenge passed")
    return True


def goto_with_cloudflare(page, url, wait_until="domcontentloaded", timeout=45000, label=None):
    """Navigates and automatically handles a Cloudflare challenge if present."""
    response = page.goto(url, wait_until=wait_until, timeout=timeout)
    solve_cloudflare_challenge(page, label=label or url)
    return response


def handle_adblock_and_vignettes(page):
    """Dismisses Google Vignettes (#google_vignette), CMP consent, and Aternos popups."""
    # 1. URL hash check
    try:
        if "google_vignette" in page.url:
            clean_url = page.url.split("#")[0]
            page.goto(clean_url, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1000)
    except Exception:
        pass

    # 2. Frame dismiss buttons
    try:
        for frame in page.frames:
            try:
                dismiss_btn = frame.locator("#dismiss-button, div[id='dismiss-button'], div[aria-label='Close ad']")
                if dismiss_btn.count() > 0 and dismiss_btn.first.is_visible():
                    dismiss_btn.first.click(force=True, timeout=2000)
                    page.wait_for_timeout(500)
            except Exception:
                pass
    except Exception:
        pass

    # 3. DOM popup dismiss buttons
    try:
        page.evaluate("""() => {
            const selectors = [
                'button:has-text("Continue")',
                '.btn-continue',
                '.adblock-continue',
                'button:has-text("Okay")',
                '.alert-okay',
                '.btn-okay',
                '.btn-primary:has-text("Continue")',
                '#dismiss-button',
                '.fc-button.fc-cta-consent'
            ];
            for (const sel of selectors) {
                try {
                    const el = document.querySelector(sel);
                    if (el && el.offsetParent !== null) {
                        el.click();
                    }
                } catch(e) {}
            }
        }""")
    except Exception:
        pass


def sync_logs_to_storage():
    """Numbers the log based on central repo count and uploads to Discord and GitHub."""
    if not os.path.exists("Server Logs.txt"):
        return

    log("Starting log upload sequence...")

    try:
        url = f"https://api.github.com/repos/{CENTRAL_REPO}/contents/Logs"
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code == 200:
            files = r.json()
            count = len([f for f in files if f['name'].startswith('Server Logs') and f['name'].endswith('.txt')])
            num = count + 1
        else:
            num = 1
    except Exception as e:
        log(f"⚠ Numbering error: {e}. Using timestamp failsafe.")
        num = datetime.now().strftime("%H%M")

    clean_name = f"Server Logs {num}"
    filename = f"{clean_name}.txt"
    file_path = "Server Logs.txt"

    try:
        with open(file_path, 'rb') as f:
            payload = {"content": f"**{clean_name}**"}
            files = {'file': (filename, f)}
            requests.post(WEBHOOK_URL, data=payload, files=files, timeout=15)
        log(f"✓ Uploaded to Discord: {filename}")
    except Exception as e:
        log(f"Discord error: {e}")

    try:
        url = f"https://api.github.com/repos/{CENTRAL_REPO}/contents/Logs/{filename}"
        with open(file_path, "rb") as f:
            content = base64.b64encode(f.read()).decode("utf-8")

        data = {"message": f"Add {filename} Locally", "content": content}

        r = requests.put(url, json=data, headers=HEADERS, timeout=20)
        if r.status_code in [200, 201]:
            log(f"✓ Saved to central-storage: {filename}")
        else:
            log(f"❌ GitHub Storage failed: {r.text}")
    except Exception as e:
        log(f"GitHub Storage error: {e}")


def process_logs_filter():
    """Filters logs with unique symbols, duplicate check, and total time at the top."""
    input_filename = 'Logs.txt'
    output_filename = 'Server Logs.txt'
    log_pattern = re.compile(r"\[(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}):\d{2}.*?\]\s+Player\s+(connected|disconnected):\s+([^,]+)")

    symbols = {
        "Shayan1509": "✷",
        "Zeeshan0908": "✦",
        "Ahmadmirza238": "⬧",
        "Zeeshan3702": "✧",
        "nightmare25505": "★"
    }

    sessions, total_seconds, output_content = {}, {}, []

    try:
        with open(input_filename, 'r', encoding="utf-8") as f:
            for line in f:
                if "Player connected: Bot" in line or "Player disconnected: Bot" in line:
                    continue
                match = log_pattern.search(line)
                if match:
                    date_val, time_val, action, name = match.groups()
                    name = name.strip()
                    symbol = symbols.get(name, "•")
                    dt = datetime.strptime(f"{date_val} {time_val}", "%Y-%m-%d %H:%M")
                    formatted_time = dt.strftime("%d/%m/%y %I:%M %p")
                    status = action.capitalize()
                    log_entry = f"{symbol} [{formatted_time}] {name} {status}\n\n"
                    
                    if not output_content or output_content[-1] != log_entry:
                        output_content.append(log_entry)
                    if action == "connected":
                        sessions[name] = dt
                    elif action == "disconnected" and name in sessions:
                        duration = dt - sessions[name]
                        total_seconds[name] = total_seconds.get(name, 0) + duration.total_seconds()
                        del sessions[name]

        if not output_content:
            log("No player activity found. Skipping file creation.")
            return False

        final_file_data = ["Total Connection Time\n\n"]
        for player, seconds in total_seconds.items():
            h, m = int(seconds // 3600), int((seconds % 3600) // 60)
            h_label = "hour" if h == 1 else "hours"
            m_label = "minute" if m == 1 else "minutes"
            final_file_data.append(f"{player}: {h} {h_label} {m} {m_label}\n")
        final_file_data.append("\n---\n\n")
        final_file_data.extend(output_content)

        with open(output_filename, 'w', encoding="utf-8") as out_file:
            out_file.writelines(final_file_data)
        log("✓ Filtration Success: Results saved to 'Server Logs.txt'")
        return True
    except FileNotFoundError:
        log("Error: Could not find 'Logs.txt'")
        return False


def save_logs_action(page):
    """Saves prior session logs with a strict timeout so it never hangs server startup."""
    log("Navigating to Logs to archive prior session...")
    fresh_log_url = f"{LOG_URL}?t={int(time.time())}"
    try:
        goto_with_cloudflare(page, fresh_log_url, timeout=30000, label="log page")
        handle_adblock_and_vignettes(page)
        page.wait_for_timeout(2000)
        page.wait_for_selector(LOG_CONTENT_SELECTOR, timeout=10000)
        log_text = page.locator(LOG_CONTENT_SELECTOR).first.inner_text()
        with open("Logs.txt", "w", encoding="utf-8") as f:
            f.write(log_text)
        return process_logs_filter()
    except Exception as e:
        log(f"Notice: Could not archive prior logs ({e}). Proceeding with server start.")
        return False
    finally:
        try:
            goto_with_cloudflare(page, "https://aternos.org/server/", timeout=30000, label="server dashboard")
            handle_adblock_and_vignettes(page)
        except Exception:
            pass


def handle_notifications(page):
    """Priority-based notification and EULA handler."""
    try:
        # Priority 1: EULA Acceptance
        eula_btn = page.get_by_role("button", name="Yes, I accept the EULA.", exact=False)
        if eula_btn.count() > 0 and eula_btn.first.is_visible():
            eula_btn.first.click()
            log("✓ EULA accepted.")
            return True

        # Priority 2: Generic 'No' Button
        no_btn = page.get_by_role("button", name="No", exact=True)
        if no_btn.count() > 0 and no_btn.first.is_visible():
            no_btn.first.click()
            log("✓ Notification prompt handled.")
            return True
    except Exception:
        pass
    return False


def try_click_start_gate(page):
    """
    Aternos sometimes gates start behind a rewarded-ad dialog
    ("Please watch this short advertisement to start your free server.").
    On the runner the ad may not load, so clicking the gate's Start button is
    best-effort; the real fallback is trigger_start_request() below.
    """
    try:
        gate = page.get_by_text(re.compile("watch this short advertisement|start your free server", re.I))
        if gate.count() == 0 or not gate.first.is_visible():
            return False
    except Exception:
        return False

    try:
        buttons = page.get_by_role("button", name="Start", exact=True)
        for i in range(buttons.count()):
            btn = buttons.nth(i)
            if not btn.is_visible():
                continue
            # Skip the real dashboard start button (#start).
            try:
                if btn.evaluate("el => el.id === 'start'"):
                    continue
            except Exception:
                pass
            btn.click(timeout=5000)
            log("✓ Clicked ad-gate Start button.")
            page.wait_for_timeout(2000)
            return True
    except Exception as e:
        log(f"Ad-gate click note: {e}")
    return False


def trigger_start_request(page):
    """
    Calls Aternos' start endpoint directly using the page's own cookies/token.
    This bypasses the frontend rewarded-ad gate, which cannot complete on a
    headless CI runner when ad resources fail to load.
    """
    try:
        token = page.evaluate("""() => {
            try { if (window.AJAX_TOKEN) return String(window.AJAX_TOKEN); } catch (e) {}
            return null;
        }""")
    except Exception:
        token = None

    try:
        server = page.evaluate("""() => {
            if (typeof window.SERVER_ID === 'string' && window.SERVER_ID) return window.SERVER_ID;
            const el = document.querySelector('[data-server-id]');
            if (el) { const v = el.getAttribute('data-server-id'); if (v) return v; }
            const m = location.pathname.match(/\\/servers\\/([^/?#]+)/);
            return m ? m[1] : null;
        }""")
    except Exception:
        server = None

    sec = None
    cookie_names = []
    try:
        for cookie in page.context.cookies():
            name = cookie.get("name") or ""
            value = cookie.get("value") or ""
            cookie_names.append(name)
            if sec is None and "_SEC_" in name and value:
                key = name.split("_SEC_", 1)[1]
                if key:
                    sec = f"{key}:{value}"
    except Exception as e:
        log(f"Could not read cookies for SEC: {e}")

    if not sec:
        try:
            cookie_str = page.evaluate("() => document.cookie || ''")
            for part in (cookie_str or "").split(";"):
                part = part.strip()
                if "_SEC_" in part and "=" in part:
                    name, value = part.split("=", 1)
                    key = name.split("_SEC_", 1)[1]
                    if key and value:
                        sec = f"{key}:{value}"
                        break
        except Exception:
            pass

    if not token or not sec:
        log(f"Direct start request skipped: missing token/sec (hasToken={bool(token)}, hasSec={bool(sec)}, server={server}, cookies={cookie_names[:12]})")
        return False

    try:
        result = page.evaluate(
            """async ({token, sec, server}) => {
                const params = new URLSearchParams();
                params.set('access-credits', 'false');
                params.set('TOKEN', token);
                params.set('SEC', sec);
                if (server) params.set('SERVER', server);
                const resp = await fetch('/ajax/server/start?' + params.toString(), {
                    method: 'GET',
                    credentials: 'include',
                    headers: {'X-Requested-With': 'XMLHttpRequest'}
                });
                const text = await resp.text();
                let json = null;
                try { json = JSON.parse(text); } catch (e) {}
                return {ok: resp.ok, status: resp.status, json, body: text.slice(0, 300), server};
            }""",
            {"token": token, "sec": sec, "server": server},
        )
    except Exception as e:
        log(f"Direct start request failed: {e}")
        return False

    log(f"Direct start request: {result}")
    return bool(result and result.get("ok"))


def get_server_status(page):
    try:
        return page.locator(STATUS_LABEL_SELECTOR).first.inner_text().strip().lower()
    except Exception:
        return "unknown"


def wait_for_online(page, start_already_clicked=False, log_pending=False):
    log("Monitoring progress...")
    last_printed_state = ""
    queue_printed = False
    overall_start_time = time.time()
    start_time = time.time()
    notif_handled = False
    start_clicked = start_already_clicked
    logs_attempted = log_pending

    # Max 20 minutes wait
    MAX_WAIT_SECONDS = 20 * 60

    while time.time() - overall_start_time < MAX_WAIT_SECONDS:
        handle_adblock_and_vignettes(page)
        if is_cloudflare_challenge(page):
            solve_cloudflare_challenge(page, label="server dashboard")
            last_printed_state = ""
            continue
        if not notif_handled:
            if handle_notifications(page):
                notif_handled = True

        status = get_server_status(page)

        # Offline state - Click Start!
        if "offline" in status and not start_clicked:
            start_btn = page.locator(START_BUTTON_SELECTOR).first
            if start_btn.count() > 0 and start_btn.is_visible() and start_btn.is_enabled():
                if not logs_attempted:
                    logs_attempted = True
                    log_pending = save_logs_action(page)
                    # Re-verify start button after returning from logs
                    start_btn = page.locator(START_BUTTON_SELECTOR).first

                log("Clicking Start button...")
                handle_adblock_and_vignettes(page)
                start_btn.click(force=True)
                log("✓ Start button clicked.")
                start_clicked = True
                start_time = time.time()
                time.sleep(5)

                # Aternos may gate the start behind a rewarded-ad dialog. The ad
                # often can't load on the runner (WARP blocks ad domains), so
                # fall back to calling the start endpoint directly.
                if "offline" in get_server_status(page):
                    try_click_start_gate(page)
                    page.wait_for_timeout(3000)
                if "offline" in get_server_status(page):
                    trigger_start_request(page)
                    page.wait_for_timeout(3000)
                continue

        # If stuck in offline after clicking start for > 35s, refresh
        if "offline" in status and start_clicked:
            elapsed = time.time() - start_time
            if elapsed > 35:
                log(f"Stuck Offline for {int(elapsed)}s after clicking start. Refreshing...")
                page.reload(wait_until="domcontentloaded", timeout=20000)
                handle_adblock_and_vignettes(page)
                solve_cloudflare_challenge(page, label="server dashboard reload")
                page.wait_for_timeout(3000)
                notif_handled = False
                start_clicked = False
                start_time = time.time()

        if "online" in status:
            log("🟢 Server is now Online!")
            if log_pending:
                sync_logs_to_storage()
            return True

        if status != last_printed_state and status != "unknown":
            if "preparing" in status: log("🟠 Status: Preparing...")
            elif "loading" in status: log("🟠 Status: Loading...")
            elif "starting" in status: log("🟢 Status: Starting...")
            elif "stopping" in status: log("🔴 Status: Stopping...")
            elif "saving" in status: log("🔴 Status: Saving...")
            else: log(f"Server status: {status}")
            last_printed_state = status

        if "queue" in status:
            start_time = time.time()
            if not queue_printed:
                try:
                    q_time = page.locator(QUEUE_TIME_SELECTOR).first.inner_text().strip()
                    if q_time:
                        log(f"🟡 Queue Remaining: {q_time}")
                        queue_printed = True
                except Exception:
                    pass

        # Confirm queue popup if present
        confirm = page.locator(CONFIRM_BUTTON_SELECTOR).first
        if confirm.count() > 0 and confirm.is_visible() and confirm.is_enabled():
            confirm.click(force=True)
            log("✓ Confirm button clicked.")
            try:
                confirm.wait_for(state="hidden", timeout=10000)
            except Exception:
                pass

        time.sleep(4)

    log("Timeout waiting for server to reach online state.")
    return False


def is_on_server_dashboard(url):
    """
    True for both the current dashboard pattern (/servers/<id>/) and the
    legacy alias (/server/). /servers/ and /servers (the server list) are not
    dashboards.
    """
    if re.search(r"/servers/[^/?#]+", url):
        return True
    return "/server" in url and "/servers" not in url


def login_and_select_server(page):
    log("Navigating to Aternos...")
    goto_with_cloudflare(page, "https://aternos.org/go/", timeout=60000, label="Aternos login page")
    handle_adblock_and_vignettes(page)

    # 1. Already on server dashboard?
    if is_on_server_dashboard(page.url):
        log("Already on server dashboard.")
        return True

    # 2. Check if we need to log in
    if not is_on_server_dashboard(page.url) and "/servers" not in page.url:
        if not USERNAME or not PASSWORD:
            raise ValueError("Missing ATERNOS_USER or ATERNOS_PASS environment variables.")
        
        log("Filling login credentials...")
        user_input = page.locator(USERNAME_SELECTOR).first
        user_input.wait_for(state="visible", timeout=25000)
        user_input.fill(USERNAME)
        
        pass_input = page.locator(PASSWORD_SELECTOR).first
        pass_input.wait_for(state="visible", timeout=10000)
        pass_input.fill(PASSWORD)
        
        login_btn = page.locator(LOGIN_BUTTON_SELECTOR).first
        # Aternos' frontend can re-render this button, so the visibility wait
        # can flake. Submitting with Enter is enough; the click is best-effort.
        try:
            login_btn.wait_for(state="visible", timeout=8000)
            login_btn.click(timeout=5000)
        except Exception as e:
            log(f"Login button click skipped: {e}")
        try:
            pass_input.press("Enter")
        except Exception:
            pass
        handle_adblock_and_vignettes(page)
        page.wait_for_timeout(3000)
        solve_cloudflare_challenge(page, label="after login")

        # The login POST occasionally lands slowly; /servers/ is the reliable
        # post-login landing page either way.
        if not is_on_server_dashboard(page.url) and "/servers" not in page.url:
            goto_with_cloudflare(page, "https://aternos.org/servers/", timeout=45000, label="servers list")
            page.wait_for_timeout(2000)
            handle_adblock_and_vignettes(page)

    # 3. Select the server from /servers/
    if not is_on_server_dashboard(page.url):
        log("Selecting server card...")
        handle_adblock_and_vignettes(page)

        # Clicking the card can be swallowed by an ad overlay; the card is a
        # plain link, so resolve its href and navigate to the dashboard URL.
        server_href = None
        try:
            server_href = page.evaluate("""() => {
                const cards = Array.from(document.querySelectorAll("a[href*='/servers/']"));
                const card = cards.find(a => /\\/servers\\/[^/?#]+/.test(a.getAttribute('href') || ''));
                return card ? card.getAttribute('href') : null;
            }""")
        except Exception as e:
            log(f"Could not read server card link: {e}")

        if server_href:
            target_url = urllib.parse.urljoin("https://aternos.org", server_href)
            log(f"Opening dashboard: {target_url}")
            goto_with_cloudflare(page, target_url, timeout=60000, label="server dashboard")

        # Fallback: click the card (or the server name) if navigation failed.
        if not is_on_server_dashboard(page.url):
            try:
                card = page.get_by_role("link", name=re.compile("2-Dost", re.I)).or_(
                    page.locator(SERVER_SELECTOR)
                ).first
                card.wait_for(state="visible", timeout=15000)
                card.click(force=True)
            except Exception as e:
                log(f"Server card click note: {e}. Trying direct navigation to /server/...")
                goto_with_cloudflare(page, "https://aternos.org/server/", timeout=45000, label="server dashboard")

        # Wait up to 20s for the dashboard to settle (it can redirect
        # /servers/<id>/ -> /server/).
        start_t = time.time()
        while time.time() - start_t < 20:
            handle_adblock_and_vignettes(page)
            solve_cloudflare_challenge(page, max_wait=10, label="server dashboard")
            if is_on_server_dashboard(page.url):
                break
            page.wait_for_timeout(1000)

    if not is_on_server_dashboard(page.url):
        save_debug_artifacts(page, "dashboard_navigation_failed")
        raise Exception(f"Failed to arrive on server dashboard. Current URL: {page.url}")

    handle_adblock_and_vignettes(page)
    solve_cloudflare_challenge(page, label="server dashboard")
    page.wait_for_selector(STATUS_LABEL_SELECTOR, state="attached", timeout=25000)
    log(f"Successfully arrived on server dashboard: {page.url}")
    return True


def launch_browser(p):
    """
    Launches a real, headed Chrome (via Xvfb in CI). A headed branded Chrome
    has a coherent fingerprint, which is what keeps Cloudflare from serving the
    'Verify you are human' challenge. Falls back to bundled Chromium if Chrome
    is not installed on the runner.
    """
    common_args = ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]
    candidates = (
        {"channel": "chrome", "headless": False, "args": common_args},
        {"headless": False, "args": common_args},
        {"headless": True, "args": common_args},
    )

    last_error = None
    for kwargs in candidates:
        try:
            browser = p.chromium.launch(**kwargs)
            variant = kwargs.get("channel", "bundled-chromium")
            log(f"Browser launched: {variant} (headless={kwargs['headless']})")
            return browser
        except Exception as e:
            last_error = e
            variant = kwargs.get("channel", "bundled-chromium")
            log(f"Browser launch failed for {variant} (headless={kwargs['headless']}): {e}")

    raise last_error


def new_context(browser):
    # No custom user-agent / viewport: they contradict the real browser
    # version and are a strong Cloudflare bot signal.
    return browser.new_context(
        no_viewport=True,
        locale="en-US",
        ignore_https_errors=True,
    )


def main():
    log("Bot Started.")
    with sync_playwright() as p:
        browser = launch_browser(p)

        fail_count = 0
        context = None
        page = None
        while fail_count < 3:
            # A fresh context clears cf_clearance/cookies from a failed attempt.
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            context = new_context(browser)
            page = context.new_page()
            page.set_default_timeout(30000)
            page.set_default_navigation_timeout(60000)
            try:
                login_and_select_server(page)
                break
            except Exception as e:
                fail_count += 1
                save_debug_artifacts(page, f"login_fail_attempt_{fail_count}")
                log(f"Stuck at login/select. Attempt {fail_count}/3. Error: {e}")
                page.close()
                if fail_count >= 3:
                    log("Failed 3 times. Shutting down.")
                    browser.close()
                    sys.exit(1)

        try:
            page.wait_for_timeout(2000)
            handle_notifications(page)
            status = get_server_status(page)

            if "online" in status:
                log("🟢 Already Online. Closing bot.")
                return

            if "loading" in status or "starting" in status:
                log("Server is Loading/Starting. Skipping logs...")
                wait_for_online(page, start_already_clicked=True, log_pending=False)
            elif any(x in status for x in ["stopping", "saving"]):
                log(f"Server is {status.upper()}. Waiting for 'Offline' to process logs...")
                wait_for_online(page, start_already_clicked=False, log_pending=False)
            else:
                wait_for_online(page, start_already_clicked=False, log_pending=False)

        except Exception as e:
            log(f"Critical Error: {e}")
        finally:
            log("Bot shutting down.")
            browser.close()


if __name__ == "__main__":
    main()
