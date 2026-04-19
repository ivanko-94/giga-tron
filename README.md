# 3dSky Model Image Downloader

Automatically downloads the preview image for every 3D model zip file stored
in the `example-directory-structure/` folder.

---

## What it does

1. Scans `example-directory-structure/` for every `.zip` file.
2. Uses the filename (without `.zip`) as a search term on [3dsky.org](https://3dsky.org).
3. Opens the first search result.
4. Downloads the first product image and saves it as **`<model-name>.png`** in
   the same folder.

If a `.png` with the same name already exists the file is skipped, so you can
re-run the script safely at any time.

---

## How to run (double-click)

1. Make sure **Python 3.10 or newer** is installed on your computer.
   - Download from <https://www.python.org/downloads/>
   - **Important:** during installation, tick **"Add Python to PATH"**.
2. Double-click **`run.bat`**.
3. The first time you run it the script will:
   - Create an isolated Python environment (`.venv/` folder).
   - Download the required packages automatically.
   - Download a small web browser (~150 MB, one-time only).
4. The script then searches 3dsky.org for each model and saves the images.
5. A summary is printed at the end. Press any key to close the window.

---

## Files

| File | Purpose |
|---|---|
| `run.bat` | Double-click launcher — handles all setup and runs the script |
| `scraper.py` | Main Python script |
| `requirements.txt` | Python package list (managed automatically by `run.bat`) |
| `example-directory-structure/` | Put your `.zip` files here; images are saved here too |

---

## Requirements

| Requirement | Notes |
|---|---|
| Windows 10 / 11 | `run.bat` is Windows-only |
| Python 3.10+ | Free download from python.org |
| Internet connection | Required to search 3dsky.org and download images |

---

## Troubleshooting

**"Python was not found"**
: Install Python from <https://www.python.org/downloads/> and make sure you
  tick *"Add Python to PATH"* during setup.

**"Failed to install required packages"**
: You may be behind a corporate proxy. Try running the script connected to a
  different network, or ask your IT team to whitelist `pypi.org`.

**A model shows `No search results found`**
: 3dsky.org did not return results for that filename. A `*_debug.png`
  screenshot is saved next to the zip file so you can see what the browser
  found. The model may not exist on the site or may be named differently.

**A model shows `No product image found`**
: The model page loaded but the script could not locate an image. Check the
  `*_debug.png` screenshot. This can happen if 3dsky.org changes its page
  layout; contact the developer to update the script.

---

## Running automatically (scheduled)

To run the downloader every night without any manual action:

1. Press **Win + R**, type `taskschd.msc`, press Enter.
2. Click **Create Basic Task…** in the right panel.
3. Name it e.g. *3dSky Downloader*, click Next.
4. Choose a trigger (e.g. *Daily*), set the time, click Next.
5. Choose **Start a program**, click Next.
6. In *Program/script* enter the full path to `run.bat`, e.g.:
   ```
   C:\work\giga-tron\run.bat
   ```
7. Finish the wizard.

The Task Scheduler will run `run.bat` at the chosen time. Images already
downloaded are skipped, so only new zip files are processed each run.
