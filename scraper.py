"""
3dsky.org image downloader.

For each archive file in example-directory-structure/, searches 3dsky.org for
the model by filename (minus extension), opens the first result, and saves the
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

# Compound suffixes must be checked before single suffixes (longest match first).
_COMPOUND_SUFFIXES = [
    ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst",
    ".tar.lz4", ".tar.lzma", ".tar.lz",
]
_SINGLE_SUFFIXES = {
    ".zip", ".rar", ".7z", ".tar",
    ".tgz", ".tbz2", ".tbz", ".txz", ".tzst",
    ".gz", ".bz2", ".xz", ".lzma", ".lz4", ".zst", ".lz",
    ".cab",
}


def _is_archive(path: Path) -> bool:
    name = path.name.lower()
    return (
        any(name.endswith(ext) for ext in _COMPOUND_SUFFIXES)
        or path.suffix.lower() in _SINGLE_SUFFIXES
    )


def _archive_stem(path: Path) -> str:
    """Return the filename with all archive suffixes stripped."""
    name = path.name
    for ext in _COMPOUND_SUFFIXES:
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return path.stem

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


# Attributes that carry a full-size / zoom URL, tried before falling back to src.
_ZOOM_ATTRS = [
    "data-zoom",
    "data-zoom-src",
    "data-zoom-image",
    "data-original",
    "data-full",
    "data-fullsize",
    "data-large",
    "data-src-zoom",
    "data-original-src",
]


def _best_srcset_url(srcset: str) -> str:
    """Return the URL with the largest width/density descriptor from a srcset string."""
    best_url, best_val = "", 0.0
    for entry in srcset.split(","):
        tokens = entry.strip().split()
        if not tokens:
            continue
        url = tokens[0]
        val = 1.0
        if len(tokens) > 1:
            try:
                val = float(tokens[1].rstrip("wx"))
            except ValueError:
                pass
        if val > best_val:
            best_val, best_url = val, url
    return best_url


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
    """Return the URL of the highest-resolution product image, or None."""

    await page.evaluate("window.scrollBy(0, 400)")
    await asyncio.sleep(1.5)

    def _clean(src: str) -> str | None:
        src = src.strip()
        if not src or src.endswith(".svg"):
            return None
        if any(skip in src.lower() for skip in ("logo", "icon", "avatar", "flag")):
            return None
        return src if src.startswith("http") else f"https://3dsky.org{src}"

    # Click the first thumbnail in the left-column strip. This loads the
    # full-size version into the main canvas, making it the largest image
    # on the page by natural dimensions.
    for sel in [
        ".swiper-slide:first-child img",
        ".swiper-slide img",
        "[class*='thumb'] img",
        "[class*='thumbnail'] img",
        "[class*='gallery'] img",
        "[class*='preview'] img",
    ]:
        thumb = await page.query_selector(sel)
        if not thumb:
            continue
        try:
            await thumb.click()
            await asyncio.sleep(1.5)
        except Exception:
            pass
        break

    # Grab all images after the click and return the one with the most pixels.
    img_data = await page.evaluate("""() => {
        const attrs = ['src','srcset','data-src','data-lazy-src',
                       'data-zoom','data-zoom-src','data-zoom-image',
                       'data-original','data-full','data-fullsize',
                       'data-large','data-src-zoom','data-original-src'];
        return Array.from(document.querySelectorAll('img')).map(img => {
            const out = { natural: img.naturalWidth * img.naturalHeight };
            for (const a of attrs) out[a] = img.getAttribute(a) || '';
            return out;
        });
    }""")

    def _best_src_for(d: dict) -> str:
        for attr in _ZOOM_ATTRS:
            val = (d.get(attr) or "").strip()
            if val and not val.endswith(".svg"):
                return val
        srcset = (d.get("srcset") or "").strip()
        if srcset:
            return _best_srcset_url(srcset)
        return (d.get("src") or d.get("data-src") or d.get("data-lazy-src") or "").strip()

    best = max(
        (d for d in img_data if _clean(_best_src_for(d))),
        key=lambda d: d["natural"],
        default=None,
    )
    return _clean(_best_src_for(best)) if best else None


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
    archive_files = sorted(f for f in MODELS_DIR.iterdir() if f.is_file() and _is_archive(f))
    if not archive_files:
        print(f"No archive files found in: {MODELS_DIR}")
        return

    print(f"Found {len(archive_files)} archive(s).\n")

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
        for i, zip_path in enumerate(archive_files, 1):
            model_name = _archive_stem(zip_path)
            output_path = zip_path.parent / f"{model_name}.png"

            print(f"[{i}/{len(archive_files)}] {model_name}")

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
            if i < len(archive_files):
                await asyncio.sleep(1.5)  # polite delay between requests

        await browser.close()

    print("=" * 44)
    print(f"  Finished: {ok_count} saved, {fail_count} failed.")
    print("=" * 44)


if __name__ == "__main__":
    asyncio.run(main())
