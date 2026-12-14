"""Listing of generated images, shared by the local showcase and the admin page."""
import os
import re

IMAGE_NAME = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png")


def png_size(path):
    """Read width and height from the PNG header so a gallery can reserve space."""
    try:
        with open(path, "rb") as file:
            header = file.read(24)
    except OSError:
        return {}
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return {}
    return {"width": int.from_bytes(header[16:20], "big"), "height": int.from_bytes(header[20:24], "big")}


def list_page(output, query, url_prefix="/images/"):
    """Return one page of generated images in `output`, newest first.

    `query` is a parse_qs-style dict with optional `limit` and `cursor`. The
    cursor is the (mtime_ns, name) of the last image already shown, so images
    generated while someone is browsing do not shift later pages.
    """
    limit = query.get("limit", ["20"])[-1]
    if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
        raise ValueError("limit must be between 1 and 100.")
    limit = int(limit)
    cursor = query.get("cursor", [None])[-1]
    if cursor is not None:
        mtime, _, name = cursor.partition("_")
        if not re.fullmatch(r"[0-9]{1,20}", mtime) or not IMAGE_NAME.fullmatch(name):
            raise ValueError("Invalid cursor.")
        cursor = (int(mtime), name)
    entries = []
    if output.is_dir():
        with os.scandir(output) as scan:
            for entry in scan:
                if not IMAGE_NAME.fullmatch(entry.name):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        entries.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
                except FileNotFoundError:
                    continue
    entries.sort(reverse=True)
    total = len(entries)
    if cursor is not None:
        entries = [entry for entry in entries if entry < cursor]
    page = entries[:limit]
    return {"images": [{"url": f"{url_prefix}{name}", "created_at": mtime / 1e9, **png_size(output / name)}
                       for mtime, name in page],
            "total": total,
            "next_cursor": f"{page[-1][0]}_{page[-1][1]}" if len(entries) > limit else None}
