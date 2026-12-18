#!/usr/bin/env python3
"""Сбор кадров вызова домофона для будущего распознавания хозяев.

Этап 1: только копим данные, ничего не открываем и не шлём.
Всё лежит в /media/faces (не в /config/www: кадры не должны отдаваться по HTTP).

  /media/faces/calls/ГГГГ-ММ-ДД/ЧЧММСС/clip.mp4    ролик с запасом назад (camera.record)
  /media/faces/calls/ГГГГ-ММ-ДД/ЧЧММСС/frames/     кадры f_001.jpg ... (2 к/с)
  /media/faces/calls/ГГГГ-ММ-ДД/ЧЧММСС/probe.json  частый пинг телефонов после вызова
  /media/faces/calls/ГГГГ-ММ-ДД/ЧЧММСС/clip.json   длительность ролика и число кадров
  /media/faces/opens/ГГГГ-ММ-ДД/ЧЧММСС/...         то же для открытия калитки без звонка
                                                   (с 11.12.2026: хозяева чаще открывают сами)
  /media/faces/calls.jsonl                         журнал: одна JSON-строка на событие

Подкоманды (их вызывает shell_command из HA, автоматизации в automations/faces.yaml):
  probe   <dir>                   создать папку и в фоне 90 с пинговать телефоны
  extract <dir>                   дождаться clip.mp4 и нарезать кадры ffmpeg-ом
  log     <dir|-> <b64json>       дописать строку в журнал, подмешав probe.json и clip.json;
                                  строке вызова — gate_open_s по строкам gate_open в журнале
  prune                           удалить ролики старше CLIP_DAYS (кадры и журнал остаются)
<dir> — папка под calls/ (вызов) или opens/ (открытие без звонка).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path("/media/faces")
CALLS = ROOT / "calls"
OPENS = ROOT / "opens"
JOURNAL = ROOT / "calls.jsonl"

# Телефоны хозяев: те же адреса, что у пинг-трекеров device_tracker.alex / .tanya.
PHONES = {"alex": "192.168.0.11", "tanya": "192.168.0.12"}
PROBE_SECONDS = 90
PROBE_STEP = 1.0

# Сколько секунд вперёд пишет camera.record (duration в automations/faces.yaml).
# Фактически ролик идёт примерно на 1 с дальше запрошенного.
CLIP_FORWARD_S = 8
# То же для ролика открытия без звонка (faces_open_capture).
OPEN_FORWARD_S = 4
FRAMES_FPS = 2
CLIP_DAYS = 30
# Открытие калитки позже этого после вызова к вызову не относим.
GATE_WINDOW_S = 60


def call_dir_arg(raw: str) -> Path:
    path = Path(raw).resolve()
    if CALLS.resolve() not in path.parents and OPENS.resolve() not in path.parents:
        raise SystemExit(f"dir must be under {CALLS} or {OPENS}")
    return path


def is_open_dir(path: Path) -> bool:
    return OPENS.resolve() in path.parents


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------- probe

def ping_once(ip: str) -> bool | None:
    try:
        res = subprocess.run(["ping", "-c", "1", "-W", "1", ip],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    except FileNotFoundError:
        return None  # в контейнере нет ping — отметим в probe.json
    except subprocess.TimeoutExpired:
        return False
    return res.returncode == 0


def probe_phone(name: str, ip: str, t0: float, out: dict) -> None:
    rec = {"ip": ip, "ok_at_start": None, "first_ok_s": None, "last_ok_s": None,
           "ok": 0, "tries": 0, "error": None}
    out[name] = rec
    while (now := time.monotonic()) - t0 < PROBE_SECONDS:
        ok = ping_once(ip)
        if ok is None:
            rec["error"] = "no ping binary"
            return
        rel = round(now - t0, 1)
        rec["tries"] += 1
        if rec["ok_at_start"] is None:
            rec["ok_at_start"] = ok
        if ok:
            rec["ok"] += 1
            rec["last_ok_s"] = rel
            if rec["first_ok_s"] is None:
                rec["first_ok_s"] = rel
        time.sleep(max(0.0, PROBE_STEP - (time.monotonic() - now)))


def cmd_probe(call_dir: Path) -> None:
    call_dir.mkdir(parents=True, exist_ok=True)
    # Отцепиться от shell_command: у него таймаут 60 с, а пинг идёт 90 с.
    if os.fork() > 0:
        return
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.monotonic()
    phones: dict = {}
    threads = [threading.Thread(target=probe_phone, args=(n, ip, t0, phones)) for n, ip in PHONES.items()]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    write_json(call_dir / "probe.json",
               {"started": started, "seconds": PROBE_SECONDS, "step_s": PROBE_STEP, "phones": phones})
    os._exit(0)


# -------------------------------------------------------------- extract

def wait_stable(path: Path, timeout: float = 45.0) -> bool:
    """camera.record дописывает файл после окончания записи: ждём, пока размер перестанет расти."""
    deadline = time.monotonic() + timeout
    last = -1
    while time.monotonic() < deadline:
        size = path.stat().st_size if path.exists() else -1
        if size > 0 and size == last:
            return True
        last = size
        time.sleep(3)
    return False


def cmd_extract(call_dir: Path) -> None:
    clip = call_dir / "clip.mp4"
    # В ролике вызова отмечаем момент нажатия, в ролике открытия — момент открытия.
    at_key, forward = ("open_at_s", OPEN_FORWARD_S) if is_open_dir(call_dir) else ("ring_at_s", CLIP_FORWARD_S)
    info: dict = {"clip": clip.name, "ok": False, "duration_s": None, "frames": 0,
                  "fps": FRAMES_FPS, at_key: None, "error": None}
    if not wait_stable(clip):
        info["error"] = "clip.mp4 not ready"
        write_json(call_dir / "clip.json", info)
        return
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(clip)],
                             capture_output=True, text=True, timeout=20)
        info["duration_s"] = round(float(out.stdout.strip()), 2)
        # Момент события внутри ролика: всё, что до него, — запас назад.
        info[at_key] = round(max(0.0, info["duration_s"] - forward - 1), 1)
    except (ValueError, subprocess.SubprocessError, FileNotFoundError) as err:
        info["error"] = f"ffprobe: {err}"
    frames = call_dir / "frames"
    frames.mkdir(exist_ok=True)
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(clip),
                        "-vf", f"fps={FRAMES_FPS}", "-q:v", "3", str(frames / "f_%03d.jpg")],
                       check=True, timeout=50)
        info["frames"] = len(list(frames.glob("f_*.jpg")))
        info["ok"] = info["frames"] > 0
    except (subprocess.SubprocessError, FileNotFoundError) as err:
        info["error"] = f"ffmpeg: {err}"
    write_json(call_dir / "clip.json", info)


# ------------------------------------------------------------------ log

def last_ring_dir() -> Path | None:
    days = sorted(p for p in CALLS.glob("????-??-??") if p.is_dir())
    for day in reversed(days):
        calls = sorted(p for p in day.iterdir() if p.is_dir())
        if calls:
            return calls[-1]
    return None


def gate_open_after(ring_ts: str) -> float | None:
    """Секунды от вызова до первого открытия калитки (строки gate_open в журнале)."""
    ring = datetime.fromisoformat(ring_ts)
    try:
        lines = JOURNAL.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            rec = json.loads(line)
            if rec.get("event") != "gate_open":
                continue
            delta = (datetime.fromisoformat(rec["ts"]) - ring).total_seconds()
        except (ValueError, KeyError, TypeError):
            continue
        if 0 <= delta <= GATE_WINDOW_S:
            return round(delta, 1)
    return None


def cmd_log(call_arg: str, payload_b64: str) -> None:
    try:
        record = json.loads(base64.b64decode(payload_b64, validate=True))
    except (ValueError, json.JSONDecodeError) as err:
        raise SystemExit(f"bad payload: {err}") from err
    if not isinstance(record, dict) or "event" not in record or "ts" not in record:
        raise SystemExit("payload must be an object with ts and event")
    if call_arg != "-":
        call_dir = call_dir_arg(call_arg)
        record["dir"] = call_dir.relative_to(ROOT).as_posix()
        record["probe"] = read_json(call_dir / "probe.json")
        record["clip"] = read_json(call_dir / "clip.json")
        if record["event"] == "ring":
            record["gate_open_s"] = gate_open_after(record["ts"])
    elif record["event"] in ("phone_home", "gate_open"):
        # Сколько прошло от последнего вызова. Папка вызова создаётся в момент нажатия,
        # а строка вызова пишется только через ~95 с — поэтому смотрим на папку.
        last = last_ring_dir()
        if last is not None:
            ring = datetime.strptime(f"{last.parent.name} {last.name}", "%Y-%m-%d %H%M%S")
            ts = datetime.fromisoformat(record["ts"]).replace(tzinfo=None)
            record["since_last_ring_s"] = round((ts - ring).total_seconds())
            record["last_ring_dir"] = last.relative_to(ROOT).as_posix()
    ROOT.mkdir(parents=True, exist_ok=True)
    with JOURNAL.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------- prune

def cmd_prune() -> None:
    limit = time.time() - CLIP_DAYS * 86400
    for base in (CALLS, OPENS):
        for clip in base.glob("????-??-??/??????/clip.mp4"):
            if clip.stat().st_mtime < limit:
                clip.unlink()


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["probe"] and len(args) == 2:
        cmd_probe(call_dir_arg(args[1]))
    elif args[:1] == ["extract"] and len(args) == 2:
        cmd_extract(call_dir_arg(args[1]))
    elif args[:1] == ["log"] and len(args) == 3:
        cmd_log(args[1], args[2])
    elif args == ["prune"]:
        cmd_prune()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
