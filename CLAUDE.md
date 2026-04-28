# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

A Windows-based web scraper that finds and downloads product images for 3D model files from 3dsky.org. It scans `example-directory-structure/` for `.zip` files, searches for each by filename, and saves the first product image as a `.png` alongside the zip.

## Running

```bat
run.bat
```

This handles everything: verifies Python 3.10+, creates `.venv/`, installs `requirements.txt`, downloads Playwright's Chromium (~150 MB, one-time), then runs the scraper. Safe to re-run — existing `.png` files are skipped.

To run the scraper directly after setup:
```bash
python scraper.py
```

## Architecture

**`scraper.py`** is the entire application. Key flow:

1. **Discovery** — scans `example-directory-structure/` for `.zip` files
2. **Search** — constructs a 3dsky.org search URL from the filename, opens it in headless Chromium via Playwright async API
3. **Retry logic** — if no results found, retries with a shortened name (prefix before the first `.`)
4. **Result link** — `_find_result_link()` tests multiple CSS selectors in priority order to find the model page URL
5. **Image URL** — `_find_image_url()` uses a multi-strategy approach: gallery/carousel selectors → `src`/`srcset` attributes (picks highest resolution from srcset) → filters out logos/icons by filename → falls back to largest image by pixel dimensions
6. **Download** — fetches with spoofed `User-Agent` and `Referer` headers, converts to RGB PNG via Pillow

On failure, a `*_debug.png` screenshot is saved next to the zip for troubleshooting. A 1.5-second delay is used between requests.

## Dependencies

- `playwright>=1.44` — headless Chromium browser automation
- `Pillow>=10.0` — image format conversion and saving
- `requests>=2.31` — HTTP image download

No test framework is present.
