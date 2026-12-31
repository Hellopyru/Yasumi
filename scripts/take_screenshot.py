"""Headless verification: send a prompt to a running Yasumi and screenshot it.

Requires Yasumi to already be serving (default http://127.0.0.1:8842).

Two things this has to get right, both of which silently produce a useless
screenshot if ignored:

  * the boot animation (ui/boot.js) covers the HUD for ~8s and only detaches
    when it finishes or is skipped — so skip it and wait for #boot to go away
    before touching the chat;
  * the restored session already contains settled `.msg.assistant` rows, so
    waiting for "an assistant row that isn't .thinking" matches instantly
    against an OLD reply. Wait for the count to grow, then for the LAST row
    to settle.
"""

import asyncio
import os
import sys

from playwright.async_api import async_playwright

URL = os.environ.get("YASUMI_URL", "http://127.0.0.1:8842")
PROMPT = os.environ.get("YASUMI_PROMPT", "tell me a joke")
SHOT = os.environ.get(
    "YASUMI_SHOT",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "yasumi_screenshot.png"))
REPLY_TIMEOUT_MS = int(os.environ.get("YASUMI_TIMEOUT_MS", "120000"))

ROW = ".msg.assistant"
SETTLED = ".msg.assistant:not(.thinking)"


async def dismiss_boot(page) -> None:
    """Skip the startup animation and wait for its overlay to detach."""
    if await page.locator("#boot").count() == 0:
        return
    await page.keyboard.press("Escape")
    try:
        await page.wait_for_selector("#boot", state="detached", timeout=20000)
    except Exception:
        await page.evaluate(
            "() => { const b = document.getElementById('boot');"
            " if (b && b.parentNode) b.parentNode.removeChild(b); }")


async def main() -> int:
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 720})
        page.on("console", lambda m: print("Browser console:", m.text))
        page.on("pageerror", lambda e: print("Browser error:", e))

        try:
            # "load" (not domcontentloaded) — boot.js starts on the load event
            await page.goto(URL, wait_until="load")
            await dismiss_boot(page)
            await page.wait_for_selector("#chat-input", timeout=30000)

            before = await page.locator(ROW).count()
            await page.fill("#chat-input", PROMPT)
            await page.keyboard.press("Enter")

            # a NEW row must appear (the session may already hold old ones)
            await page.wait_for_function(
                "n => document.querySelectorAll('.msg.assistant').length > n",
                arg=before, timeout=30000)
            # ...and that last row must shed `thinking`, i.e. finish streaming
            await page.wait_for_function(
                """() => {
                    const r = document.querySelectorAll('.msg.assistant');
                    const last = r[r.length - 1];
                    return last && !last.classList.contains('thinking');
                }""", timeout=REPLY_TIMEOUT_MS)

            # a row holds one .msg-text per streamed segment (tool chips get
            # their own, often empty) — the reply is the last non-empty one.
            parts = await (page.locator(SETTLED).last
                           .locator(".msg-text").all_inner_texts())
            reply = next((t.strip() for t in reversed(parts) if t.strip()), "")
        except Exception as exc:
            # still capture the failed state — that's the point of a screenshot
            await page.screenshot(path=SHOT)
            print("FAILED: %s: %s" % (type(exc).__name__, exc))
            print("Screenshot of the failure saved to %s" % SHOT)
            await browser.close()
            return 1

        await page.screenshot(path=SHOT)
        await browser.close()

    print("Prompt: %s" % PROMPT)
    print("Reply:  %s" % (reply or "<empty>"))
    print("Screenshot saved to %s" % SHOT)
    return 0 if reply else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
