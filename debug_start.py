"""Temporary diagnostics: click the watch-ad gate's own Start button."""
import json
import os
import sys

import bot
from patchright.sync_api import sync_playwright

os.makedirs("artifacts", exist_ok=True)
start_responses = []


def dump(page, name):
    try:
        page.screenshot(path=f"artifacts/{name}.png", full_page=True, timeout=15000)
    except Exception as e:
        print("screenshot failed:", e, flush=True)
    with open(f"artifacts/{name}.html", "w", encoding="utf-8") as f:
        f.write(page.content())
    print(f"saved artifacts/{name}.png/.html", flush=True)


with sync_playwright() as p:
    browser = bot.launch_browser(p)
    context = bot.new_context(browser)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(60000)

    page.on("response", lambda r: start_responses.append({"status": r.status, "url": r.url[:220]})
            if "/ajax/server/start" in r.url else None)

    bot.login_and_select_server(page)
    print("ON DASHBOARD:", bot.get_server_status(page), flush=True)
    print("logs result:", bot.save_logs_action(page), flush=True)

    page.locator(bot.START_BUTTON_SELECTOR).first.click(force=True)
    page.wait_for_timeout(4000)
    print("STATUS AFTER #start:", bot.get_server_status(page), flush=True)

    buttons = page.get_by_role("button", name="Start", exact=True)
    print("Start buttons:", buttons.count(), flush=True)
    for i in range(buttons.count()):
        b = buttons.nth(i)
        try:
            info = b.evaluate("""e => {
                const chain = [];
                let n = e;
                while (n) { chain.push({tag: n.tagName, id: n.id, cls: String(n.className).slice(0,80)}); n = n.parentNode || (n.getRootNode() || {}).host; }
                const root = e.getRootNode();
                const host = root && root.host ? root.host : null;
                let nearby = '';
                if (host && host.parentElement) nearby = (host.parentElement.innerText || '').replace(/\\s+/g,' ').slice(0, 300);
                return {chain: chain.slice(0, 8), visible: !!e.offsetParent, nearby: nearby, html: e.outerHTML.slice(0, 200)};
            }""")
            print(i, json.dumps(info), flush=True)
        except Exception as e:
            print(i, "info error:", e, flush=True)

    gate = None
    for i in range(buttons.count()):
        b = buttons.nth(i)
        try:
            if b.is_visible() and b.evaluate("e => e.id") != "start":
                gate = b
                break
        except Exception:
            pass

    if gate:
        print("--- normal click on gate Start ---", flush=True)
        try:
            gate.click(timeout=10000)
            print("gate click returned", flush=True)
        except Exception as e:
            print("gate click error:", type(e).__name__, str(e)[:400], flush=True)

        for i in range(60):
            page.wait_for_timeout(1000)
            st = bot.get_server_status(page)
            if i % 5 == 0 or "offline" not in st:
                print(f"t+{i+1}s status={st!r} start_reqs={len(start_responses)}", flush=True)
            if "offline" not in st:
                break
    else:
        print("no gate button found", flush=True)

    print("FINAL STATUS:", bot.get_server_status(page), flush=True)
    print("START RESPONSES:", json.dumps(start_responses[-10:]), flush=True)
    dump(page, "gate_final")
    browser.close()

print("DEBUG GATE DONE", flush=True)
