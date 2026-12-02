"""Temporary diagnostics: what happens when we click Start on the dashboard?"""
import json
import os
import sys
import time

import bot
from patchright.sync_api import sync_playwright

os.makedirs("artifacts", exist_ok=True)

console = []
dialogs = []
responses = []


def dump(page, name):
    try:
        page.screenshot(path=f"artifacts/{name}.png", full_page=True, timeout=15000)
    except Exception as e:
        print("screenshot failed:", e, flush=True)
    with open(f"artifacts/{name}.html", "w", encoding="utf-8") as f:
        f.write(page.content())
    print(f"saved artifacts/{name}.png/.html", flush=True)


def describe(page, label):
    info = page.evaluate("""() => {
        const b = document.querySelector('#start');
        let cover = null, box = null;
        if (b) {
            const r = b.getBoundingClientRect();
            box = {x: r.x, y: r.y, w: r.width, h: r.height};
            const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            if (el) cover = {tag: el.tagName, id: el.id, cls: el.className, text: (el.innerText || '').slice(0, 80)};
        }
        const visible = [];
        document.querySelectorAll('.modal, .alert, .noty, .toast, [class*=modal], [class*=toast], [class*=notification]').forEach(e => {
            if (e.offsetParent !== null && (e.innerText || '').trim()) {
                visible.push({cls: e.className, text: (e.innerText || '').replace(/\\s+/g, ' ').slice(0, 200)});
            }
        });
        return {
            url: location.href,
            title: document.title,
            status: (document.querySelector('.statuslabel-label') || {}).innerText || null,
            startBox: box,
            startDisabled: b ? b.disabled : null,
            topElementAtStart: cover,
            visibleNotices: visible.slice(0, 10),
            body: (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 900)
        };
    }""")
    print(f"=== {label} ===", flush=True)
    print(json.dumps(info, indent=1)[:4000], flush=True)


with sync_playwright() as p:
    browser = bot.launch_browser(p)
    context = bot.new_context(browser)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(60000)

    page.on("console", lambda m: console.append(f"{m.type}: {m.text}") if len(console) < 60 else None)
    page.on("dialog", lambda d: (dialogs.append({"type": d.type, "message": d.message}), d.dismiss()) and None)
    page.on("response", lambda r: responses.append({"status": r.status, "method": r.request.method, "url": r.url[:180]})
            if ("ajax" in r.url or "/panel/" in r.url) and len(responses) < 60 else None)

    bot.login_and_select_server(page)
    print("ON DASHBOARD:", page.url, "|", bot.page_title(page), flush=True)
    if os.environ.get("VISIT_LOG") == "1":
        print("--- visiting logs first (as wait_for_online does) ---", flush=True)
        print("logs result:", bot.save_logs_action(page), flush=True)
        print("BACK ON DASHBOARD:", page.url, "|", bot.page_title(page), flush=True)
    describe(page, "before click")
    dump(page, "before_click")

    start = page.locator(bot.START_BUTTON_SELECTOR).first
    print("start count:", page.locator(bot.START_BUTTON_SELECTOR).count(),
          "visible:", start.is_visible(), "enabled:", start.is_enabled(), flush=True)

    print("--- playwright click ---", flush=True)
    try:
        start.click(force=True)
        print("click returned", flush=True)
    except Exception as e:
        print("click error:", type(e).__name__, e, flush=True)

    for i in range(8):
        page.wait_for_timeout(1000)
        st = bot.get_server_status(page)
        print(f"t+{i+1}s status={st!r}", flush=True)
        if "offline" not in st:
            break

    describe(page, "after playwright click")
    dump(page, "after_click")

    if "offline" in bot.get_server_status(page):
        print("--- DOM click fallback ---", flush=True)
        try:
            page.evaluate("() => { const b = document.querySelector('#start'); if (b) b.click(); }")
        except Exception as e:
            print("dom click error:", e, flush=True)
        for i in range(8):
            page.wait_for_timeout(1000)
            st = bot.get_server_status(page)
            print(f"t+{i+1}s status={st!r}", flush=True)
            if "offline" not in st:
                break
        describe(page, "after DOM click")
        dump(page, "after_dom_click")

    print("DIALOGS:", json.dumps(dialogs), flush=True)
    print("CONSOLE:", json.dumps(console[-30:]), flush=True)
    print("PANEL RESPONSES:", json.dumps(responses[-30:]), flush=True)
    browser.close()

print("DEBUG START DONE", flush=True)
