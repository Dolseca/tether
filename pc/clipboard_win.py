"""Windows clipboard: read and write text, images and copied files."""
import io
import time

import win32clipboard as wcb
import win32con
from PIL import Image, ImageGrab

CF_PNG = wcb.RegisterClipboardFormat("PNG")


def sequence() -> int:
    """Changes every time anything is copied. Cheap to poll."""
    return wcb.GetClipboardSequenceNumber()


def _open(retries: int = 10) -> None:
    for _ in range(retries):
        try:
            wcb.OpenClipboard()
            return
        except Exception:  # another app holds the clipboard
            time.sleep(0.05)
    wcb.OpenClipboard()


def read():
    """Returns ("text", str) | ("image", PIL.Image) | ("files", [paths]) | (None, None)."""
    try:
        grabbed = ImageGrab.grabclipboard()
    except Exception:
        grabbed = None
    if isinstance(grabbed, Image.Image):
        return "image", grabbed
    if isinstance(grabbed, list) and grabbed:
        return "files", [str(p) for p in grabbed]
    _open()
    try:
        if wcb.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            text = wcb.GetClipboardData(win32con.CF_UNICODETEXT)
            if text:
                return "text", text
    finally:
        wcb.CloseClipboard()
    return None, None


def write_text(text: str) -> int:
    _open()
    try:
        wcb.EmptyClipboard()
        wcb.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        wcb.CloseClipboard()
    return sequence()


def write_image(img: Image.Image) -> int:
    """Puts an image on the clipboard as DIB (all apps) and PNG (keeps transparency)."""
    png = io.BytesIO()
    img.save(png, "PNG")
    bmp = io.BytesIO()
    img.convert("RGB").save(bmp, "BMP")
    dib = bmp.getvalue()[14:]  # drop the BITMAPFILEHEADER
    _open()
    try:
        wcb.EmptyClipboard()
        wcb.SetClipboardData(win32con.CF_DIB, dib)
        wcb.SetClipboardData(CF_PNG, png.getvalue())
    finally:
        wcb.CloseClipboard()
    return sequence()
