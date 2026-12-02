"""Temporary diagnostics: inspect and click the 'watch ad to start' gate."""
import json
import os
import sys
import time

import bot
from patchright.sync_api import sync_playwright

os.makedirs("artifacts", exist_ok=True)


def dump(page, name):
    try:
        page.screenshot(path=f"artifacts/{name}.png", full_page=True, timeout=15000)
    except Exception as e:
        print("screenshot failed:", e, flush=True)
    with open(f"artifacts/{name}.html", "w", encoding="utf-8") as f:
        f.write(page.content())
    print(f"saved artifacts/{name}.png/.html", flush=True)


DEEP_INFO = """() => {
    const out = {buttons: [], textNodes: []};
    function walk(root) {
        root.querySelectorAll('*').forEach(el => {
            const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
            if (el.tagName === 'BUTTON' || /watch this short advertisement/i.test(txt)) {
                out.buttons.push({
                    tag: el.tagName, id: el.id, cls: String(el.className).slice(0, 120),
                    text: txt.slice(0, 180), disabled: el.disabled === true,
                    html: el.outerHTML.slice(0, 500), vis: !!el.offsetParent
                });
            }
            if (el.shadowRoot) walk(el.shadowRoot);
        });
    }
    walk(document);
    return out;
}"""


with sync_playwright() as p:
    browser = bot.launch_browser(p)
    context = bot.new_context(browser)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.set_default_navigation_timeout(60000)

    bot.login_and_select_server(page)
    print("ON DASHBOARD:", page.url, "|", bot.page_title(page), flush=True)
    if os.environ.get("VISIT_LOG") == "1":
        print("logs result:", bot.save_logs_action(page), flush=True)

    print("--- clicking #start to trigger any gate ---", flush=True)
    try:
        page.locator(bot.START_BUTTON_SELECTOR).first.click(force=True)
    except Exception as e:
        print("click error:", e, flush=True)
    page.wait_for_timeout(5000)
    print("STATUS AFTER CLICK:", bot.get_server_status(page), flush=True)

    info = page.evaluate(DEEP_INFO)
    print("DEEP BUTTONS:", json.dumps(info, indent=1)[:6000], flush=True)
    dump(page, "gate")

    # Playwright role locators pierce open shadow roots.
    start_buttons = page.get_by_role("button", name="Start", exact=True)
    print("visible Start buttons:", start_buttons.count(), flush=True)
    for i in range(start_buttons.count()):
        b = start_buttons.nth(i)
        try:
            print(i, "visible:", b.is_visible(), "text:", repr(b.inner_text()[:80]),
                  "html:", b.evaluate("e => e.outerHTML.slice(0,300)"), flush=True)
        except Exception as e:
            print(i, "error:", e, flush=True)

    chosen = None
    for i in range(start_buttons.count()):
        b = start_buttons.nth(i)
        try:
            if b.is_visible() and b.evaluate("e => e.id") != "start":
                chosen = b
                break
        except Exception:
            pass
    if chosen is None and start_buttons.count() > 0:
        chosen = start_buttons.last

    if chosen is not None and "offline" in bot.get_server_status(page):
        print("--- clicking gate Start button ---", flush=True)
        try:
            chosen.click(force=True, timeout=10000)
            print("gate click returned", flush=True)
        except Exception as e:
            print("gate click error:", type(e).__name__, e, flush=True)

        for i in range(30):
            page.wait_for_timeout(1000)
            st = bot.get_server_status(page)
            if i % 3 == 0 or "offline" not in st:
                print(f"t+{i+1}s status={st!r}", flush=True)
            if "offline" not in st:
                break
    else:
        print("no gate button to click or already started", flush=True)

    print("FINAL STATUS:", bot.get_server_status(page), flush=True)
    dump(page, "final")
    browser.close()

print("DEBUG ADWALL DONE", flush=True)
