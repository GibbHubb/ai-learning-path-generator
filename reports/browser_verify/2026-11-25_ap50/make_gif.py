"""Record docs/media/generate.gif: Playwright screenshots as frames, Pillow writes the GIF.

Usage: python make_gif.py <base_url> <out_gif>
Run against gif_server.py + the Vite dev server (see gif_server.py's docstring for
what is scripted and what is real). No ffmpeg needed.
"""
import io
import sys
import time

from PIL import Image
from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1], sys.argv[2]
W, H = 1000, 700
FPS = 6
frames = []


def grab(page, n=1):
    """Capture n frames at FPS (each screenshot is ~1 frame of real time)."""
    for _ in range(n):
        t = time.monotonic()
        img = Image.open(io.BytesIO(page.screenshot(type="png"))).convert("RGB")
        frames.append(img.resize((W * 3 // 4, H * 3 // 4), Image.LANCZOS))
        time.sleep(max(0.0, 1 / FPS - (time.monotonic() - t)))


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": W, "height": H})
    page.goto(BASE)
    page.wait_for_selector("#goal")
    grab(page, 6)
    for ch in "Learn Python for data analysis":
        page.type("#goal", ch)
        grab(page)
    grab(page, 3)
    page.click("button[type=submit]")
    page.wait_for_selector(".milestone-toggle", timeout=30000)
    grab(page, 6)
    first = page.locator(".milestone-toggle").first
    first.click()
    first.scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, 120)")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and page.locator(".link-status").count() == 0:
        grab(page)
    page.locator(".milestone-resources").first.scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, 160)")
    grab(page, 30)  # hold on the labels
    browser.close()

# A shared adaptive palette keeps the file small and the colours stable.
palette_src = frames[-1].quantize(colors=128, method=Image.MEDIANCUT)
q = [f.quantize(palette=palette_src, dither=Image.NONE) for f in frames]
durations = [int(1000 / FPS)] * len(q)
durations[-1] = 2500
q[0].save(OUT, save_all=True, append_images=q[1:], duration=durations, loop=0, optimize=True)
print(f"{len(q)} frames -> {OUT}")
