#!/usr/bin/env python3
"""Фото для Telegram после открытия калитки: четыре кадра ролика склейкой 2×2.

Ролик /config/www/domofon.mp4 пишет gate_open через camera.record с запасом назад
(automations/automations.yaml): он начинается примерно за 10 с до открытия,
когда посетитель ещё у калитки. Один кадр в момент открытия часто пустой —
человек уже прошёл, — поэтому в фото четыре кадра, равномерно по ролику.

Берутся только ключевые кадры (у домофона раз в 2 с): ffmpeg не раскодирует
остальные, на сервере это ~1 с CPU на ролик 15–20 с.

Результат — /config/www/domofon.jpg (1920×1080, ~350 КБ), подменяется атомарно.
Код выхода не 0 — склейки нет, автоматизация берёт обычный снимок камеры.
"""

import os
import subprocess
import sys

CLIP = "/config/www/domofon.mp4"
OUT = "/config/www/domofon.jpg"
TILES = 4


def keyframe_count(clip: str) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-skip_frame", "nokey", "-select_streams", "v:0",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", clip],
        capture_output=True, text=True, timeout=30, check=True)
    return len([line for line in out.stdout.splitlines() if line.strip()])


def main() -> int:
    if not os.path.getsize(CLIP):
        return 1
    count = keyframe_count(CLIP)
    if count < TILES:
        print(f"в ролике {count} ключевых кадров, нужно {TILES}", file=sys.stderr)
        return 1
    picks = sorted({round(i * count / TILES) for i in range(TILES)})
    select = "+".join(f"eq(n\\,{n})" for n in picks)
    tmp = OUT + ".tmp.jpg"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-skip_frame", "nokey", "-i", CLIP,
         "-vf", f"select='{select}',scale=960:540,tile=2x2",
         "-frames:v", "1", "-q:v", "4", tmp],
        timeout=50, check=True)
    if not os.path.getsize(tmp):
        return 1
    os.replace(tmp, OUT)
    print(f"кадры {picks} из {count}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError) as err:
        print(err, file=sys.stderr)
        sys.exit(1)
