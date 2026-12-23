"""End-to-end test for ..\\resize-images.bat.

Creates random pictures in ..\\test-images, runs the script the way a double
click would (through cmd.exe) and checks the results independently of what the
script says about itself. The folder is left behind so you can look at it.

Only the TEST needs Python with Pillow and numpy; the script needs nothing.

    python img-resise\\test\\run_tests.py
"""
import contextlib
import csv
import ctypes
import hashlib
import io
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms, ImageDraw, PngImagePlugin

Image.MAX_IMAGE_PIXELS = None
HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "resize-images.bat"
OUT = HERE.parent / "test-images"
MARKER = ".created-by-run_tests"
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
OLD_TIME = 1_600_000_000  # every fixture gets this modification time
# Not valid XMP on purpose: Windows' strict metadata parser rejects it, like some real photos.
XMP = b"http://ns.adobe.com/xap/1.0/\0<x:xmpmeta xmlns:x='adobe:ns:meta/'>test</x:xmpmeta>"
COMMENT = b"made by run_tests"
UNICODE_NAME = "\u017dalac \u2014 \u5199\u771f [1] (1) & 50% off!.jpg"
# HDR colour information: BT.2100 PQ, mastering display and content light level.
HDR_CHUNKS = [(b"cICP", bytes([9, 16, 0, 1])), (b"mDCV", bytes(range(24))),
              (b"cLLI", struct.pack(">II", 10_000_000, 4_000_000))]
ADAM7 = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
failures = []


def check(ok, what):
    if not ok:
        failures.append(what)
        print(f"  FAIL: {what}")


# ----------------------------- picture factory -----------------------------
def random_picture(width, height, mode="RGB", seed=0):
    """Smooth random colours, random shapes and a patch of pure noise."""
    rng = np.random.default_rng(seed)
    r = random.Random(seed)
    bands = len(Image.new(mode, (1, 1)).getbands())

    def as_image(a):
        return Image.fromarray(a if bands > 1 else a[..., 0], mode)

    small = rng.integers(0, 256, (max(2, height // 250), max(2, width // 250), bands), dtype=np.uint8)
    img = as_image(small).resize((width, height), Image.BILINEAR)
    draw = ImageDraw.Draw(img)
    for _ in range(30):
        x, y = r.randrange(width), r.randrange(height)
        box = [x, y, x + r.randrange(2, max(3, width // 6)), y + r.randrange(2, max(3, height // 6))]
        colour = tuple(r.randrange(256) for _ in range(bands))
        shape = draw.ellipse if r.random() < 0.5 else draw.rectangle
        shape(box, fill=colour if bands > 1 else colour[0])
    patch = rng.integers(0, 256, (min(height, 128), min(width, 128), bands), dtype=np.uint8)
    img.paste(as_image(patch), (width - patch.shape[1], height - patch.shape[0]))  # odd-edge check
    return img


def exif_block(width, height, orientation):
    """A small little-endian EXIF block with size tags in IFD0 and the Exif sub-IFD."""
    def ifd(entries):
        body = struct.pack("<H", len(entries))
        for tag, kind, count, value in entries:
            body += struct.pack("<HHI", tag, kind, count)
            body += struct.pack("<HH", value, 0) if kind == 3 else struct.pack("<I", value)
        return body + struct.pack("<I", 0)

    main = ifd([(0x0100, 4, 1, width), (0x0101, 4, 1, height), (0x010F, 2, 8, 74),
                (0x0112, 3, 1, orientation), (0x8769, 4, 1, 82)])
    sub = ifd([(0x9003, 2, 20, 124), (0xA002, 4, 1, width), (0xA003, 3, 1, height)])
    return (b"Exif\0\0II*\0" + struct.pack("<I", 8) + main + b"TestCam\0" + sub
            + b"2024:05:06 07:08:09\0")


def add_jpeg_segments(path, *segments):
    data = path.read_bytes()
    pos = 2
    if data[pos:pos + 2] == b"\xff\xe0":
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    blob = b"".join(b"\xff" + bytes([m]) + (len(p) + 2).to_bytes(2, "big") + p for m, p in segments)
    path.write_bytes(data[:pos] + blob + data[pos:])


def jpeg_segments(data):
    pos, found = 2, []
    while data[pos] == 0xFF and data[pos + 1] != 0xDA:
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        found.append((data[pos + 1], data[pos + 4:pos + 2 + length]))
        pos += 2 + length
    return found


def png_chunks(data):
    pos, found = 8, []
    while pos + 12 <= len(data):
        n = int.from_bytes(data[pos:pos + 4], "big")
        found.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]))
        pos += 12 + n
    return found


def write_png(path, pixels, depth, colour_type, interlace=False, extra=()):
    """Writes PNGs that Pillow cannot produce (16-bit colour, interlacing, any extra chunk)."""
    height, width = pixels.shape[:2]
    pixels = pixels.astype(">u2" if depth == 16 else "u1")
    lines = b""
    for x0, y0, dx, dy in ADAM7 if interlace else [(0, 0, 1, 1)]:
        part = pixels[y0::dy, x0::dx]
        if part.size:
            lines += b"".join(b"\0" + row.tobytes() for row in part)
    out = b"\x89PNG\r\n\x1a\n"
    for kind, body in [(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour_type, 0, 0, int(interlace))),
                       *extra, (b"IDAT", zlib.compress(lines, 6)), (b"IEND", b"")]:
        out += len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")
    path.write_bytes(out)


def read_png_exact(path):
    """Full-precision decoder for non-interlaced 8/16-bit PNGs: (pixels, depth, colour type)."""
    chunks = png_chunks(path.read_bytes())
    width, height, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[colour]
    bpp = channels * depth // 8
    stride = width * bpp
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    previous, rows = bytearray(stride), []
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride if kind else 0):
            a = line[i - bpp] if i >= bpp else 0
            b = previous[i]
            c = previous[i - bpp] if i >= bpp else 0
            if kind == 1:
                predictor = a
            elif kind == 2:
                predictor = b
            elif kind == 3:
                predictor = (a + b) // 2
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                predictor = a if pa <= pb and pa <= pc else b if pb <= pc else c
            line[i] = (line[i] + predictor) & 255
        rows.append(bytes(line))
        previous = line
    pixels = np.frombuffer(b"".join(rows), ">u2" if depth == 16 else np.uint8)
    return pixels.reshape(height, width, channels).astype(np.uint16 if depth == 16 else np.uint8), depth, colour


def halve(a, alpha=False):
    """Reference 2x2 box average; odd edges repeat; alpha = last channel is opacity."""
    if a.ndim == 2:
        a = a[..., None]
    a = np.pad(a, ((0, a.shape[0] % 2), (0, a.shape[1] % 2), (0, 0)), mode="edge")
    wide = np.uint64 if a.dtype.itemsize == 2 else np.uint32
    parts = []
    for top in range(0, a.shape[0], 512):
        s = a[top:top + 512].astype(wide)
        quads = [s[0::2, 0::2], s[0::2, 1::2], s[1::2, 0::2], s[1::2, 1::2]]
        result = (quads[0] + quads[1] + quads[2] + quads[3] + 2) // 4
        if alpha:
            weights = sum(q[..., -1:] for q in quads)
            weighted = sum(q * q[..., -1:] for q in quads)
            colour = np.where(weights > 0, (weighted + weights // 2) // np.maximum(weights, 1), result)
            result[..., :-1] = colour[..., :-1]
        parts.append(result.astype(a.dtype))
    return np.concatenate(parts)


# -------------------------------- fixtures ---------------------------------
def make_fixtures(folder):
    """Returns {name: (category, width, height, check kind)}."""
    plan = {}

    def add(name, category, size, kind=None):
        plan[name] = (category, size[0], size[1], kind)
        return folder / name

    def jpg(name, size, category="resize", mode="RGB", seed=1, kind="jpeg", **options):
        path = add(name, category, size, kind)
        random_picture(*size, mode=mode, seed=seed).save(path, "JPEG", quality=92, **options)
        return path

    def png(name, size, category="resize", mode="RGB", seed=1, kind="png", **options):
        path = add(name, category, size, kind)
        random_picture(*size, mode=mode, seed=seed).save(path, "PNG", compress_level=3, **options)
        return path

    photo = jpg("photo_8192x5464.jpg", (8192, 5464), seed=2, exif=exif_block(8192, 5464, 1),
                icc_profile=SRGB, dpi=(300, 300))
    add_jpeg_segments(photo, (0xE1, XMP), (0xFE, COMMENT))
    jpg("portrait rotated.jpeg", (4320, 7680), seed=3, exif=exif_block(4320, 7680, 6))
    jpg("CAMERA UPPERCASE.JPG", (7680, 4320), seed=4, progressive=True)
    jpg("panorama_16000x4000.jpg", (16000, 4000), seed=5)
    jpg("cmyk_8000x600.jpg", (8000, 600), mode="CMYK", seed=6)
    jpg("gray_8000x100.jpg", (8000, 100), mode="L", seed=7)
    jpg(UNICODE_NAME, (8000, 500), seed=8)
    jpg("readonly_8000x300.jpg", (8000, 300), seed=9)

    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "run_tests")
    png("transparent_8192x8192.png", (8192, 8192), mode="RGBA", seed=10, kind="png-alpha",
        icc_profile=SRGB, pnginfo=info, dpi=(144, 144))
    png("odd_8001x3001.png", (8001, 3001), seed=11)
    info = PngImagePlugin.PngInfo()
    info.add(b"gAMA", struct.pack(">I", 45455))
    path = add("palette_8200x500.png", "resize", (8200, 500), "palette")
    random_picture(8200, 500, seed=12).quantize(64).save(path, "PNG", pnginfo=info)
    path = add("palette_transparent_8200x200.png", "resize", (8200, 200), "palette-alpha")
    random_picture(8200, 200, seed=13).quantize(16).save(path, "PNG", transparency=0)
    png("grayalpha_8000x100.png", (8000, 100), mode="LA", seed=14, kind="gray-alpha")
    path = add("bilevel_8000x100.png", "resize", (8000, 100), "bilevel")
    random_picture(8000, 100, mode="L", seed=15).convert("1").save(path, "PNG")
    png("actually a png.jpg", (7700, 900), seed=16)
    write_png(add("interlaced_8001x501.png", "resize", (8001, 501), "png"),
              np.asarray(random_picture(8001, 501, seed=29)), 8, 2, interlace=True)
    for name, mode, key in [("colorkey_rgb_8000x100.png", "RGB", (255, 0, 255)),
                            ("colorkey_gray_8000x100.png", "L", 255)]:
        picture = random_picture(8000, 100, mode=mode, seed=28)
        picture.paste(key, (0, 0, 4001, 100))  # "see-through" left part, mixed 2x2 blocks at the border
        picture.save(add(name, "resize", (8000, 100), "color-key"), "PNG", transparency=key)

    rng = np.random.default_rng(17)
    for name, size, colour, channels in [("gray16_7700x64.png", (7700, 64), 0, 1),
                                         ("rgb16_7680x32.png", (7680, 32), 2, 3),
                                         ("rgba16_7680x32.png", (7680, 32), 6, 4),
                                         ("hdr_7680x32.png", (7680, 32), 2, 3)]:
        ramp = np.linspace(0, 65535, size[0]).astype(np.int64)
        noise = rng.integers(-3000, 3000, (size[1], size[0], channels))
        pixels = np.clip(ramp[None, :, None] + noise, 0, 65535).astype(np.uint16)
        write_png(add(name, "resize", size, "png16"), pixels, 16, colour,
                  extra=HDR_CHUNKS if name.startswith("hdr") else ())

    jpg("fullhd_1920x1080.jpg", (1920, 1080), category="small", seed=18, kind=None)
    png("almost_7679x5000.png", (7679, 5000), category="small", seed=19, kind=None)
    add("notes.jpg", "skip", (0, 0)).write_text("this is not a picture")

    path = jpg("cut_off_8000x4000.jpg", (8000, 4000), category="skip", seed=20, kind=None)
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    path = png("cut_off_8000x200.png", (8000, 200), category="skip", seed=21, kind=None)
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    path = png("broken_8000x100.png", (8000, 100), category="skip", seed=22, kind=None)
    data = bytearray(path.read_bytes())
    start = data.index(b"IDAT") + 40
    data[start:start + 200] = bytes(b ^ 0x5A for b in data[start:start + 200])
    path.write_bytes(data)
    frames = [random_picture(8000, 100, seed=s) for s in (23, 24)]
    frames[0].save(add("animated_8000x100.png", "skip", (8000, 100)), save_all=True, append_images=frames[1:])

    # Things the script must not even look at.
    (folder / "readme.txt").write_text("not a picture")
    random_picture(8000, 100, seed=25).save(folder / "scan_8000x100.bmp")
    (folder / "sub folder").mkdir()
    random_picture(8000, 100, seed=26).save(folder / "sub folder" / "inside.jpg")
    hidden = folder / "hidden_8000x100.jpg"
    random_picture(8000, 100, seed=27).save(hidden)
    ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 2)

    freeze_times(folder)
    os.chmod(folder / "readonly_8000x300.jpg", stat.S_IREAD)
    return plan


def freeze_times(folder):
    """Gives every file an old date and waits until it sticks: virus scanners
    that look at new files may put the previous date back a few seconds later."""
    files = [p for p in folder.rglob("*") if p.is_file()]
    for _ in range(12):
        for path in files:
            os.utime(path, (OLD_TIME, OLD_TIME))
        time.sleep(5)
        if all(p.stat().st_mtime_ns == OLD_TIME * 10**9 for p in files):
            return
    sys.exit("File dates keep changing - is another program modifying the test folder?")


# --------------------------------- helpers ---------------------------------
def remove_tree(path):
    def make_writable(function, target, _):
        os.chmod(target, stat.S_IWRITE)
        function(target)
    shutil.rmtree(path, onerror=make_writable)


def run_script(folder, script_folder=None, env=None):
    """Copies the script into the folder and runs it like a double click does."""
    target = (script_folder or folder) / SCRIPT.name
    shutil.copy2(SCRIPT, target)
    done = subprocess.run(["cmd", "/c", str(target)], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=900, env=env)
    output = done.stdout + done.stderr
    try:
        return done.returncode, output.decode("utf-8")
    except UnicodeDecodeError:
        return done.returncode, output.decode("oem", "replace")


def snapshot(folder):
    return {p.relative_to(folder).as_posix():
            (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns, p.stat().st_file_attributes)
            for p in folder.rglob("*") if p.is_file() and p.name != SCRIPT.name}


def count(text, label):
    found = re.search(re.escape(label) + r" \.+ (\d+)", text)
    return int(found.group(1)) if found else None


def differences(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


# ------------------------------ verification -------------------------------
def verify_picture(folder, name, kind, width, height, original):
    path = folder / name
    result = path.read_bytes()
    new_size = ((width + 1) // 2, (height + 1) // 2)
    is_png = original[:4] == b"\x89PNG"
    check(result[:4] == b"\x89PNG" if is_png else result[:3] == b"\xff\xd8\xff", f"{name}: file format changed")
    before = Image.open(io.BytesIO(original))
    after = Image.open(path)
    after.load()
    check(after.size == new_size, f"{name}: size {after.size}, expected {new_size}")

    if kind == "jpeg":
        check(after.mode == before.mode, f"{name}: mode {after.mode}, expected {before.mode}")
        if after.size == new_size and after.mode == before.mode:
            reference = halve(np.asarray(before)).astype(int)
            got = np.atleast_3d(np.asarray(after)).astype(int)
            error = np.abs(reference - got).mean()
            check(error < 4, f"{name}: picture differs from a proper downscale (mean error {error:.1f})")
    elif kind == "png16":
        source_copy = folder / ".originals" / name
        source, _, colour = read_png_exact(source_copy)
        got, depth, got_colour = read_png_exact(path)
        check(depth == 16 and got_colour == colour, f"{name}: became {depth}-bit colour type {got_colour}")
        check(np.array_equal(got, halve(source, alpha=colour == 6)), f"{name}: 16-bit pixels are wrong")
    else:
        mode = {"png": before.mode, "png-alpha": "RGBA", "palette": "RGB", "color-key": "RGBA",
                "palette-alpha": "RGBA", "gray-alpha": "RGBA", "bilevel": "L"}[kind]
        check(after.mode == mode, f"{name}: mode {after.mode}, expected {mode}")
        if after.mode == mode and after.size == new_size:
            reference = halve(np.asarray(before.convert(mode)), alpha=mode == "RGBA")
            got = np.array(np.atleast_3d(np.asarray(after)))
            if kind == "color-key":  # the hidden colour of fully see-through pixels is irrelevant
                unseen = reference[..., 3] == 0
                got[unseen, :3] = reference[unseen, :3]
            check(np.array_equal(got, reference), f"{name}: pixels are wrong")


def verify_metadata(folder, originals):
    photo = folder / "photo_8192x5464.jpg"
    exif = Image.open(photo).getexif()
    sub = exif.get_ifd(0x8769)
    check((exif.get(0x0100), exif.get(0x0101), sub.get(0xA002), sub.get(0xA003)) == (4096, 2732, 4096, 2732),
          "photo: EXIF size tags not updated")
    check(exif.get(0x010F) == "TestCam" and exif.get(0x0112) == 1 and sub.get(0x9003) == "2024:05:06 07:08:09",
          "photo: EXIF camera/date/orientation lost")
    segments = jpeg_segments(photo.read_bytes())
    check((0xE1, XMP) in segments, "photo: XMP lost")
    check((0xFE, COMMENT) in segments, "photo: comment lost")
    check(sum(m == 0xE0 for m, _ in segments) == 1, "photo: should have exactly one JFIF header")
    image = Image.open(photo)
    check(image.info.get("icc_profile") == SRGB, "photo: colour profile lost")
    check(tuple(map(int, image.info.get("dpi", (0, 0)))) == (300, 300), "photo: DPI changed")

    rotated = Image.open(folder / "portrait rotated.jpeg")
    check(rotated.size == (2160, 3840) and rotated.getexif().get(0x0112) == 6,
          "portrait: orientation handling is wrong")

    image = Image.open(folder / "transparent_8192x8192.png")
    check(image.info.get("icc_profile") == SRGB, "transparent: colour profile lost")
    check(image.info.get("Author") == "run_tests", "transparent: text chunk lost")
    check(round(image.info.get("dpi", (0, 0))[0]) == 144, "transparent: DPI changed")

    for name, expected in [("odd_8001x3001.png", []), ("palette_8200x500.png", [b"gAMA"])]:
        kinds = [k for k, _ in png_chunks((folder / name).read_bytes()) if k in (b"sRGB", b"gAMA", b"cHRM", b"iCCP")]
        check(kinds == expected, f"{name}: colour chunks are {kinds}, expected {expected}")

    chunks = png_chunks((folder / "hdr_7680x32.png").read_bytes())
    check([c for c in chunks if c[0] in dict(HDR_CHUNKS)] == HDR_CHUNKS, "hdr: HDR colour information lost")


# ---------------------------------- tests ----------------------------------
def main_folder_tests():
    if OUT.exists():
        if not (OUT / MARKER).exists():
            sys.exit(f"{OUT} exists but was not created by this test - remove or rename it first.")
        remove_tree(OUT)
    OUT.mkdir()
    (OUT / MARKER).write_text("safe to delete")
    print("Creating random pictures ...")
    plan = make_fixtures(OUT)
    originals = {name: (OUT / name).read_bytes() for name in plan}
    before = snapshot(OUT)
    by = {c: sorted(n for n, spec in plan.items() if spec[0] == c) for c in ("resize", "small", "skip")}

    print("Run 1: first double click")
    started = time.monotonic()
    code, text = run_script(OUT)
    print(text)
    print(f"(run 1 took {time.monotonic() - started:.0f} s)")
    after = snapshot(OUT)
    check(code == 0, f"run 1: exit code {code}, expected 0")
    for label, expected in [("Downsized now", len(by["resize"])), ("Small enough, not changed", len(by["small"])),
                            ("Skipped", len(by["skip"])), ("Failed", 0)]:
        check(count(text, label) == expected, f"run 1: '{label}' = {count(text, label)}, expected {expected}")
    check("Ignored (only JPG and PNG are handled): scan_8000x100.bmp" in text, "run 1: BMP not reported")

    for name in by["resize"]:
        _, width, height, kind = plan[name]
        backup = OUT / ".originals" / name
        check(backup.exists() and backup.read_bytes() == originals[name], f"{name}: backup missing or different")
        check(backup.stat().st_mtime_ns == OLD_TIME * 10**9, f"{name}: backup lost the modification date")
        verify_picture(OUT, name, kind, width, height, originals[name])
        check(after[name][1] == before[name][1], f"{name}: modification date changed")
        check(after[name][2] & 1 == before[name][2] & 1, f"{name}: read-only flag changed")
    verify_metadata(OUT, originals)
    changed = {k: (before[k], after.get(k)) for k in before if k not in by["resize"] and before[k] != after.get(k)}
    check(not changed, f"run 1: files that must not change did: {changed}")
    extra = sorted(set(after) - set(before))
    wanted = sorted([f".originals/{n}" for n in by["resize"]] + [".originals/resize-log.csv"])
    check(extra == wanted, f"run 1: unexpected new files {sorted(set(extra) ^ set(wanted))}")
    with open(OUT / ".originals" / "resize-log.csv", encoding="utf-8-sig", newline="") as log_file:
        logged = sorted(row["File"] for row in csv.DictReader(log_file))
    check(logged == by["resize"], f"run 1: log is wrong: {sorted(set(logged) ^ set(by['resize']))}")

    print("Run 2: double click again - nothing may change")
    code, text = run_script(OUT)
    check(differences(after, snapshot(OUT)) == [], f"run 2 changed {differences(after, snapshot(OUT))}")
    check(count(text, "Downsized now") == 0, "run 2: something was downsized again")
    check(count(text, "Already downsized earlier") == 1, "run 2: panorama not recognised")

    print("Run 3: log deleted - still nothing may change")
    log_path = OUT / ".originals" / "resize-log.csv"
    saved_log = log_path.read_bytes()
    log_path.unlink()
    without_log = snapshot(OUT)
    code, text = run_script(OUT)
    check(differences(without_log, snapshot(OUT)) == [], f"run 3 changed {differences(without_log, snapshot(OUT))}")
    check(count(text, "Already downsized earlier") == 1, "run 3: panorama not recognised without the log")
    log_path.write_bytes(saved_log)

    print("Run 4: an original restored by the user, and a new picture reusing an old name")
    restored, reused = "odd_8001x3001.png", "photo_8192x5464.jpg"
    run1_result = (OUT / restored).read_bytes()
    shutil.copy2(OUT / ".originals" / restored, OUT / restored)
    random_picture(8300, 600, seed=40).save(OUT / reused, "JPEG", quality=92)
    newcomer = (OUT / reused).read_bytes()
    code, text = run_script(OUT)
    check(count(text, "Downsized now") == 2, f"run 4: expected 2, got {count(text, 'Downsized now')}")
    check((OUT / restored).read_bytes() == run1_result, "run 4: restored picture not downsized the same way")
    check(not (OUT / ".originals" / "odd_8001x3001 (2).png").exists(), "run 4: identical backup duplicated")
    check((OUT / ".originals" / reused).read_bytes() == originals[reused], "run 4: first backup was overwritten!")
    second = OUT / ".originals" / "photo_8192x5464 (2).jpg"
    check(second.exists() and second.read_bytes() == newcomer, "run 4: newcomer not backed up as (2)")
    check(Image.open(OUT / reused).size == (4150, 300), "run 4: newcomer not downsized")


def temp_folder():
    return Path(tempfile.mkdtemp(prefix="imgresize-test-")).resolve()


def locked_file_tests():
    print("Run 5: files held open by other programs")
    folder = temp_folder()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p

    @contextlib.contextmanager
    def held_open(path, share):
        handle = kernel32.CreateFileW(str(path), 0x80000000, share, None, 3, 0x80, None)
        assert handle != ctypes.c_void_p(-1).value, ctypes.get_last_error()
        try:
            yield
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))

    random_picture(8000, 200, seed=50).save(folder / "locked.jpg")
    random_picture(8000, 200, seed=51).save(folder / "busy.png")
    random_picture(8000, 200, seed=52).save(folder / "z_after_failure.jpg")
    before = snapshot(folder)
    with held_open(folder / "locked.jpg", 0), held_open(folder / "busy.png", 1):
        code, text = run_script(folder)
    after = snapshot(folder)
    check(code == 1, f"run 5: exit code {code}, expected 1")
    check(all(after[k] == before[k] for k in ("locked.jpg", "busy.png")), "run 5: a locked picture was changed")
    check("cannot be read" in text, "run 5: exclusively locked file not reported")
    check("The picture was not changed." in text, "run 5: busy file failure not explained")
    check(count(text, "Downsized now") == 1 and count(text, "Failed") == 1,
          "run 5: the other picture was not processed after a failure")
    check(sorted(set(after) - set(before)) == [".originals/busy.png", ".originals/resize-log.csv",
                                               ".originals/z_after_failure.jpg"],
          f"run 5: unexpected files {sorted(set(after) - set(before))}")
    code, text = run_script(folder)
    check(code == 0 and count(text, "Downsized now") == 2, "run 5: pictures not processed once released")
    remove_tree(folder)


def guard_tests():
    print("Run 6: situations where the script must refuse or do nothing")
    folder = temp_folder()
    code, text = run_script(folder)
    check(code == 0 and "No pictures here" in text, "guards: empty folder message")

    random_picture(8000, 100, seed=60).save(folder / "a.jpg")
    before = snapshot(folder)
    backups = folder / ".originals"
    backups.write_text("a file, not a folder")
    code, text = run_script(folder)
    check(code == 1 and "is in the way" in text, "guards: '.originals' file not detected")
    backups.unlink()

    backups.mkdir()
    shutil.copy2(folder / "a.jpg", backups / "a.jpg")
    code, text = run_script(folder, script_folder=backups)
    check(code == 1 and "backup folder" in text, "guards: ran inside the backup folder")
    check((backups / "a.jpg").read_bytes() == (folder / "a.jpg").read_bytes(), "guards: backup modified")
    remove_tree(backups)

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    key = hashlib.sha256(str(folder).lower().encode("utf-8")).hexdigest().upper()
    mutex = kernel32.CreateMutexW(None, True, f"Local\\img-resize-{key}")
    code, text = run_script(folder)
    kernel32.CloseHandle(ctypes.c_void_p(mutex))
    check(code == 1 and "already running" in text, "guards: second copy not stopped")
    check(snapshot(folder) == before, "guards: picture changed while refusing")

    original = (folder / "a.jpg").read_bytes()
    backups.mkdir()
    leftovers = [folder / "~img-resize-0123.tmp", backups / "~img-resize-4567.tmp"]
    for path in leftovers:
        path.write_bytes(original[:100])  # as if the window was closed half-way
    os.chmod(leftovers[1], stat.S_IREAD)
    code, text = run_script(folder)
    check(code == 0 and count(text, "Downsized now") == 1, "guards: run after an interrupted one failed")
    check(not any(p.exists() for p in leftovers), "guards: leftovers of an interrupted run not removed")
    check(sorted(p.name for p in backups.iterdir()) == ["a.jpg", "resize-log.csv"]
          and (backups / "a.jpg").read_bytes() == original, "guards: backup wrong after an interrupted run")
    remove_tree(folder)


def non_ascii_temp_test():
    print("Run 7: a TEMP folder whose letters the Windows compiler cannot handle")
    root = temp_folder()
    pictures, temp = root / "pictures", root / "Temp \u010d\u0107 \u041a \u5199"
    pictures.mkdir()
    temp.mkdir()
    random_picture(8000, 100, seed=70).save(pictures / "a.jpg")

    def work_folders():
        return {p for name in ("ProgramData", "PUBLIC") for p in Path(os.environ[name]).glob("~img-resize-*")}

    before = work_folders()
    code, text = run_script(pictures, env={**os.environ, "TEMP": str(temp), "TMP": str(temp)})
    check(code == 0 and count(text, "Downsized now") == 1, f"run 7: failed:\n{text}")
    check(work_folders() <= before, "run 7: compile folder left behind")
    remove_tree(root)


if __name__ == "__main__":
    # A redirected stdout uses the ANSI code page, which cannot print every file name.
    sys.stdout.reconfigure(errors="replace")
    main_folder_tests()
    locked_file_tests()
    guard_tests()
    non_ascii_temp_test()
    print()
    print(f"{len(failures)} check(s) FAILED" if failures else "ALL CHECKS PASSED")
    print(f"Results left for inspection in: {OUT}")
    sys.exit(1 if failures else 0)
