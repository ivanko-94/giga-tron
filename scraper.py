"""
3dsky.org image downloader.

For each .zip file in example-directory-structure/, searches 3dsky.org for
the model by filename (minus .zip), opens the first result, and saves the
first product image as <model-name>.png in the same folder.
"""

import asyncio
import io
from pathlib import Path
from urllib.parse import quote_plus

import requests
from PIL import Image
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

MODELS_DIR = Path(__file__).parent / "example-directory-structure"

# Candidate CSS selectors tried in order; first match wins.
RESULT_LINK_SELECTORS = [
    "a[href*='/3dmodels/show/']",
    "a[href*='/3dmodel/']",
    ".model-card a",
    ".item-card a",
    "article a",
    "[class*='card'] a",
    "[class*='model'] a",
    "[class*='item'] a",
]

GALLERY_IMAGE_SELECTORS = [
    ".swiper-slide img",
    ".swiper img",
    ".carousel img",
    "[class*='gallery'] img",
    "[class*='slider'] img",
    "[class*='preview'] img",
    "[class*='main'] img",
    "picture source[srcset]",
    "picture img",
    "img[src*='cdn']",
    "img[src*='img']",
    "img[data-src]",
]


async def _find_result_link(page) -> str | None:
    """Return the href of the first model search result, or None."""
    for selector in RESULT_LINK_SELECTORS:
        el = await page.query_selector(selector)
        if el:
            href = await el.get_attribute("href") or ""
            if href:
                return href if href.startswith("http") else f"https://3dsky.org{href}"

    # Broader fallback: any link that looks like a model page
    for a in await page.query_selector_all("a[href]"):
        href = await a.get_attribute("href") or ""
        if any(kw in href for kw in ("/3dmodels/show/", "/3dmodel/", "/model/")):
            return href if href.startswith("http") else f"https://3dsky.org{href}"

    return None


async def _find_image_url(page) -> str | None:
    """Return the URL of the first usable product image, or None."""

    # Scroll down a bit to trigger lazy-load
    await page.evaluate("window.scrollBy(0, 400)")
    await asyncio.sleep(0.8)

    for selector in GALLERY_IMAGE_SELECTORS:
        el = await page.query_selector(selector)
        if not el:
            continue

        tag = await el.evaluate("e => e.tagName.toLowerCase()")

        if tag == "source":
            src = await el.get_attribute("srcset") or ""
            # srcset can be "url 1x, url 2x" — take the last (highest-res) entry
            src = src.split(",")[-1].strip().split(" ")[0]
        else:
            src = (
                await el.get_attribute("src")
                or await el.get_attribute("data-src")
                or await el.get_attribute("data-lazy-src")
                or ""
            )

        src = src.strip()
        if not src or src.endswith(".svg"):
            continue
        if any(skip in src.lower() for skip in ("logo", "icon", "avatar", "flag")):
            continue

        return src if src.startswith("http") else f"https://3dsky.org{src}"

    # Last resort: biggest <img> by natural dimensions
    imgs = await page.query_selector_all("img")
    best_src, best_area = "", 0
    for img in imgs:
        src = await img.get_attribute("src") or ""
        if not src or src.endswith(".svg"):
            continue
        if any(skip in src.lower() for skip in ("logo", "icon", "avatar")):
            continue
        w = await img.evaluate("e => e.naturalWidth") or 0
        h = await img.evaluate("e => e.naturalHeight") or 0
        if w * h > best_area:
            best_area = w * h
            best_src = src

    if best_src:
        return best_src if best_src.startswith("http") else f"https://3dsky.org{best_src}"

    return None


async def process_model(page, model_name: str, output_path: Path) -> bool:
    """Search, navigate, and download. Returns True on success."""

    search_url = f"https://3dsky.org/3dmodels?query={quote_plus(model_name)}"
    print(f"  Searching: {search_url}")

    try:
        await page.goto(search_url, wait_until="networkidle", timeout=30_000)
    except PlaywrightTimeout:
        try:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=20_000)
            await asyncio.sleep(3)
        except Exception as exc:
            print(f"  ERROR loading search page: {exc}")
            return False

    result_link = await _find_result_link(page)

    # Retry with just the numeric prefix if the full name has no results
    if not result_link and "." in model_name:
        short_name = model_name.split(".")[0]
        fallback_url = f"https://3dsky.org/3dmodels?query={quote_plus(short_name)}"
        print(f"  No results — retrying with short name: {fallback_url}")
        try:
            await page.goto(fallback_url, wait_until="networkidle", timeout=30_000)
        except PlaywrightTimeout:
            await page.goto(fallback_url, wait_until="domcontentloaded", timeout=20_000)
            await asyncio.sleep(3)
        result_link = await _find_result_link(page)

    if not result_link:
        print(f"  ERROR: No search results found for '{model_name}'")
        screenshot = output_path.with_name(f"{model_name}_debug.png")
        await page.screenshot(path=str(screenshot))
        print(f"  Debug screenshot saved: {screenshot.name}")
        return False

    print(f"  Opening model page: {result_link}")
    try:
        await page.goto(result_link, wait_until="networkidle", timeout=30_000)
    except PlaywrightTimeout:
        try:
            await page.goto(result_link, wait_until="domcontentloaded", timeout=20_000)
            await asyncio.sleep(3)
        except Exception as exc:
            print(f"  ERROR loading model page: {exc}")
            return False

    image_url = await _find_image_url(page)
    if not image_url:
        print(f"  ERROR: No product image found for '{model_name}'")
        screenshot = output_path.with_name(f"{model_name}_debug.png")
        await page.screenshot(path=str(screenshot))
        print(f"  Debug screenshot saved: {screenshot.name}")
        return False

    print(f"  Downloading: {image_url}")
    try:
        resp = requests.get(
            image_url,
            timeout=30,
            headers={
                "Referer": result_link,
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
            },
        )
        resp.raise_for_status()
    except Exception as exc:
        print(f"  ERROR downloading image: {exc}")
        return False

    img = Image.open(io.BytesIO(resp.content)).convert("RGB")
    img.save(str(output_path), "PNG")
    print(f"  Saved: {output_path.name}")
    return True


async def main():
    zip_files = sorted(MODELS_DIR.glob("*.zip"))
    if not zip_files:
        print(f"No .zip files found in: {MODELS_DIR}")
        return

    print(f"Found {len(zip_files)} zip file(s).\n")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        page = await ctx.new_page()

        ok_count = fail_count = 0
        for i, zip_path in enumerate(zip_files, 1):
            model_name = zip_path.stem
            output_path = zip_path.parent / f"{model_name}.png"

            print(f"[{i}/{len(zip_files)}] {model_name}")

            if output_path.exists():
                print(f"  Skipping — image already exists.\n")
                ok_count += 1
                continue

            success = await process_model(page, model_name, output_path)
            if success:
                ok_count += 1
            else:
                fail_count += 1

            print()
            if i < len(zip_files):
                await asyncio.sleep(1.5)  # polite delay between requests

        await browser.close()

    print("=" * 44)
    print(f"  Finished: {ok_count} saved, {fail_count} failed.")
    print("=" * 44)


if __name__ == "__main__":
    asyncio.run(main())
