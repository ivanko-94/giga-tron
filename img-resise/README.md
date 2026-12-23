# Image Downsizer

Halves very large (8K) JPG and PNG pictures in a folder. Originals are saved first.

## How to use

1. Copy `resize-images.bat` into the folder with your pictures.
2. Double-click it.
3. Wait for **FINISHED**, then press any key.

There is nothing to install. It is made for [Windows](https://www.microsoft.com/windows) 10 and 11
and uses only the [PowerShell](https://learn.microsoft.com/powershell/) and picture tools that are
already part of Windows, so it also works without an internet connection.

## What it does

- Checks every `.jpg`, `.jpeg`, `.jfif`, `.jpe` and `.png` file in that folder (not in sub-folders).
- A picture is halved when its width **or** height is 7680 pixels or more. Both sides are halved,
  so the shape stays the same.
- Before a picture is touched, it is copied to the `.originals` sub-folder and the copy is checked.
- The smaller picture is saved under the **same name**, in the same format, with the same file date.
  Camera data (EXIF), colour profile and DPI are kept.
- It is safe to run again: pictures it has already downsized are skipped. A picture that was edited
  or replaced since then is checked again like a new one.

**To undo**, copy a picture from `.originals` back into the folder. If a name was already taken there,
the backup is called `name (2).jpg`; `.originals\resize-log.csv` shows which picture it belongs to.

## If something looks wrong

- Windows may ask before running a downloaded file: choose **Run** (or **More info**, then **Run anyway**).
  You can also right-click the file, choose **Properties** and tick **Unblock**.
- Inside a ZIP file it finds no pictures. Extract the ZIP first.
- On a network folder, Windows first prints "UNC paths are not supported". This is harmless.
- If every picture fails with "Access is denied", check whether Windows
  "Controlled folder access" is protecting that folder.

## Good to know

- The backups need free disk space, about as much as the pictures being downsized.
- JPGs are saved again at quality 95, which changes pixels very slightly.
- Extra data stored after a JPG picture (HDR gain map, motion photo video) is only in the original.
- Damaged or cut-off files are skipped. Damage in the middle of a JPG cannot always be detected.
- PNGs with a colour palette become full-colour PNGs and can get larger.
- Animated PNGs, hidden files and other formats (GIF, TIFF, WEBP, HEIC...) are left alone.

The size limit and JPG quality can be changed under `Settings` near the top of the script.

## Testing

`python img-resise\test\run_tests.py` creates random pictures in `img-resise\test-images`, runs the
script on them as a double-click would and checks the results. Only the test needs
[Python](https://www.python.org/) with [Pillow](https://python-pillow.org/) and
[NumPy](https://numpy.org/).
