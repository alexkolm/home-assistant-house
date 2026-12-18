#!/usr/bin/env python3
"""Кадры калибровки рекламы YouTube с LG webOS.

save <url> <session> <index>  — скачать JPEG в /media/yt_skip/<session>/NN.jpg
report <session>              — report.json и полоска правого нижнего угла

Код возврата всегда 0. stdout: путь, skip или короткая сводка разбора.
"""

from __future__ import annotations

import json
import re
import ssl
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path("/media/yt_skip")
SESSION_RE = re.compile(r"^[0-9]{8}-[0-9]{6}$")
URL_RE = re.compile(r"^https://192\.168\.\d{1,3}\.\d{1,3}:3001/\S+$")
MAX_BYTES = 2_000_000


def main() -> None:
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "save":
            print(save(sys.argv[2], sys.argv[3], sys.argv[4]))
        elif len(sys.argv) >= 2 and sys.argv[1] == "report":
            print(report(sys.argv[2]))
        else:
            print("skip")
    except Exception as exc:
        print(f"skip {type(exc).__name__}")


def save(url: str, session: str, index: str) -> str:
    if not SESSION_RE.match(session) or not index.isdigit():
        return "skip"
    if not url or not URL_RE.match(url.strip()):
        return "skip"
    folder = ROOT / session
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{int(index):02d}.jpg"
    ctx = ssl._create_unverified_context()
    request = urllib.request.Request(url.strip(), method="GET")
    with urllib.request.urlopen(request, timeout=10, context=ctx) as response:
        blob = response.read(MAX_BYTES + 1)
    if not blob or len(blob) > MAX_BYTES or not blob.startswith(b"\xff\xd8"):
        return "skip"
    dest.write_bytes(blob)
    return str(dest)


def report(session: str) -> str:
    if not SESSION_RE.match(session):
        return "skip"
    folder = ROOT / session
    frames = sorted(
        path for path in folder.glob("*.jpg") if path.stem.isdigit()
    )
    rows = []
    prev_corner = None
    thumbs = []
    for path in frames:
        image = Image.open(path).convert("RGB")
        corner = crop_corner(image)
        gray = corner.convert("L")
        pixels = list(gray.getdata())
        white = sum(value >= 210 for value in pixels)
        mean = round(sum(pixels) / len(pixels), 1) if pixels else 0
        diff = None
        if prev_corner is not None and prev_corner.size == gray.size:
            before = list(prev_corner.getdata())
            diff = round(
                sum(abs(a - b) for a, b in zip(pixels, before)) / len(pixels),
                2,
            )
        prev_corner = gray
        rows.append(
            {
                "file": path.name,
                "white": white,
                "corner_mean": mean,
                "corner_diff": diff,
                "width": image.size[0],
                "height": image.size[1],
            }
        )
        thumbs.append(gray.resize((480, max(1, int(480 * gray.size[1] / gray.size[0])))))

    peak = max(rows, key=lambda row: row["white"])["file"] if rows else None
    jumps = sorted(
        (row for row in rows if row["corner_diff"] is not None),
        key=lambda row: row["corner_diff"],
        reverse=True,
    )
    summary = {
        "session": session,
        "frames": len(rows),
        "white_peak": peak,
        "largest_corner_changes": [
            {"file": row["file"], "corner_diff": row["corner_diff"], "white": row["white"]}
            for row in jumps[:3]
        ],
        "rows": rows,
    }
    (folder / "report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if thumbs:
        write_strip(folder / "corners.jpg", thumbs, [row["file"] for row in rows], peak)
    if not rows:
        return "frames=0"
    top = jumps[0]["file"] if jumps else "-"
    return f"frames={len(rows)} white_peak={peak} corner_jump={top}"


def crop_corner(image: Image.Image) -> Image.Image:
    width, height = image.size
    box = (
        int(width * 0.52),
        int(height * 0.70),
        width - int(width * 0.01),
        height - int(height * 0.02),
    )
    return image.crop(box)


def write_strip(path: Path, thumbs: list[Image.Image], names: list[str], peak: str | None) -> None:
    gap = 4
    label = 22
    width = thumbs[0].size[0] + 8
    row_h = thumbs[0].size[1]
    canvas = Image.new("RGB", (width, (row_h + label + gap) * len(thumbs)), (20, 20, 20))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    y = 0
    for thumb, name in zip(thumbs, names):
        rgb = thumb.convert("RGB")
        canvas.paste(rgb, (4, y))
        title = name + ("  white" if name == peak else "")
        draw.text((6, y + row_h + 2), title, fill=(255, 220, 80) if name == peak else (220, 220, 220), font=font)
        y += row_h + label + gap
    canvas.save(path, quality=85)


if __name__ == "__main__":
    main()
