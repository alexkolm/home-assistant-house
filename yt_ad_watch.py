#!/usr/bin/env python3
"""Начало рекламы YouTube на кадре LG 960×540.

Голос «Реклама началась» — по жёлтому кольцу отсчёта справа или по
белой кнопке «Пропустить». Левая надпись «Реклама» в условии больше
не участвует: длинное имя рекламодателя задерживало фразу, хотя
кольцо уже горело. Слово слева по-прежнему измеряется и пишется в
лог, и пока оно на кадре, серия не обрывается. Так «Далее» без
кольца не гасит запись раньше кнопки пропуска.

Кольцо ищется на месте и со сдвигом на 12 px влево: рядом с кнопкой
«Далее» блок справа съезжает. До 6 декабря 2026 такие кадры
(«Далее · Ещё N») не ловились вовсе, голос опаздывал на 6–19 с.
Кадр разбирается масками Pillow по нижней полосе, а не попиксельно.

После фразы серия пишется дальше, пока на кадре есть надпись, кольцо
или кнопка, и ещё 8 секунд после того как они погасли. Потолок —
90 кадров. Фраза «Реклама началась» за это время второй раз не
звучит: две минуты тишины. Если серия упёрлась в потолок, а надпись
ещё на экране, новая не начнётся, пока надпись не погаснет.

Кнопку «Пропустить» ищем уже после подтверждённого начала. Первый
кадр, где она видна, даёт одну фразу «Жму»: вместе со стартом, если
кнопка была сразу (stdout startpress), или отдельно на следующем
кадре (stdout press). Повторно за эту серию не говорим.

Перед фразой в ту же папку кладётся пребуфер: до 15 кадров за
последние 30 секунд, имена p01.jpg… В frames.log у них метка
before, вердикт детектора на том кадре и время. По ним видно, была ли
реклама на экране раньше, чем детектор решился говорить.

Громкость ТВ. Отдельно от голоса детектор ведёт признак «реклама на
экране». Первый кадр с кольцом или кнопкой включает его, и к слову
добавляется « duck» (приглушить). Конец — 3 кадра подряд без кольца,
кнопки и левой надписи или 5 кадров без кольца и кнопки, тогда к слову
добавляется « end» (вернуть громкость). Внутри рекламного блока
плашки не бывает максимум 2 кадра подряд (стык роликов, компактная
плашка). Пауза голоса на 2 минуты приглушение не блокирует: вторая
реклама за это время даёт «cool duck».

Ручная пометка (mark) снимков с ТВ не делает. Она копирует пребуфер
в /media/yt_skip/mark/<время>/ и на 20 секунд просит живой опрос
класть туда же свои кадры с вердиктом и словом, которое он вернул.
Кадры везде сохраняются байт в байт, как их отдал телевизор.

  yt_ad_watch.py <url>     скачать кадр
  yt_ad_watch.py clear     забыть паузу и серию
  yt_ad_watch.py mark      ручная пометка: пребуфер и 20 с кадров
  yt_ad_watch.py file <p>  проверить файл, состояние не трогать

Код возврата всегда 0. stdout: start, startpress, press, keep, left,
hold, cool, no, skip, cleared, marked <папка>. Вторым словом может
идти duck или end — для громкости ТВ.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageChops

STATE = Path("/tmp/yt_ad_watch.json")
LIVE = Path("/media/yt_skip/live")
# Кадры, которые ещё не стали серией. На голосе и на ручной пометке
# копируются в папку. 30 с — чтобы пометка с запозданием застала начало.
PRE = Path("/tmp/yt_ad_pre")
PRE_KEEP = 15
PRE_MAX_AGE_S = 30
# Ручная пометка: папка и сколько секунд живой опрос пишет туда кадры.
MARKS = Path("/media/yt_skip/mark")
# Провалы снимка: ТВ на смене ролика по ~9 с не отдаёт кадр, и короткий
# ролик проходит незамеченным (6 декабря 2026, 19:26). Пишем каждый
# кадр, где снимок (shot, замер автоматизации) и загрузка (fetch) вместе
# заняли не меньше STALL_S или кадра не было, и вердикт первого кадра
# после провала. Только журнал, на голос и громкость не влияет.
STALLS = Path("/media/yt_skip/stalls.log")
STALL_PENDING = Path("/tmp/yt_ad_stall")
STALL_S = 3.0
STALLS_MAX = 512_000
MARK_STATE = Path("/tmp/yt_ad_mark.json")
MARK_AFTER_S = 20
URL_PREFIX = "https://192.168."
MAX_BYTES = 2_000_000
# Надпись «Реклама»: 149–280 белых точек. Сплошная заливка слайда — около 1500.
WHITE_MIN = 90
WHITE_MAX = 400
# Та же строка правее иконки, вместе с именем рекламодателя.
# У фейерверка Dubai сумма колонок 410–420: потолок 400 отсекал
# слово, кольцо уже горело, и голос ждал следующий ролик.
TEXT_RUN_MAX = 560
COLUMN_MIN = 25
COLUMN_MAX = 220
# Кнопка: 10 полосок по 10 px, в каждой 40–85 % белого. Левее — пусто,
# правее кружок «90+» почти без белого. Проверено на 155 кадрах: 13 кнопок, 0 лишних.
PILL_LO = 0.40
PILL_HI = 0.85
PILL_NEED = 8
# Внутри кнопки тёмный текст «Пропустить ▶|»: точки темнее 110 в окне
# x +10…+90 от начала кнопки, y 482–496. У 633 кнопок архива кухни
# 207 и больше, у белого окна в кадре без рекламы (7 декабря 2026, 19:03,
# ложное OK) — 0.
PILL_INK_MIN = 60
# Где искать кнопку: обычно x 780–880; в раскладке с QR-кодом справа
# (видео сжато влево, 7 декабря 2026 hexclad.ae) кнопка на x 453–572.
# Ищем по всей полосе левее обычного места с шагом 4 px.
PILL_X_HOME = 780
PILL_X_MIN = 300
PILL_X_STEP = 4
# Форма кнопки по строкам x +10…+90, y 455–515. У настоящих кнопок
# (и в обычной раскладке, и с QR) сплошные строки y 468–503 (36 строк,
# белого 80–100 %), строки с текстом — 30–40 %, под кнопкой 0 %, над ней
# 0 % или до 40 % на светлом фоне.
PILL_Y_MIN = 455
PILL_ROW_SOLID = 0.75
PILL_ROW_TEXT = 0.25
# Высота кнопки 35–36 строк; лист с текстом в рамке (бар, 6 декабря) — 44.
PILL_ROWS = (28, 40)
PILL_EDGE = 0.5
# Кольцо: дуга и цифра внутри. К концу отсчёта дуга тонкая: у «Ещё 6»
# рядом с «Далее» всего 24 точки, поэтому нижний порог 12.
# Листва в том же углу набирает дугу, но середина пустая.
# Сплошная оранжевая заливка даёт дугу 400+ при настоящем кольце до 190.
# Глиняный горшок красится золотом и выше кольца: у настоящего кольца
# там до 50 точек, у горшка от 117.
# Где стоит кольцо: обычно центр около x 903. С кнопкой «Далее» блок
# бывает сдвинут на 12 px влево (кольцо около 891, «Ещё» 842–863).
RING_SHIFTS = (0, -12)
RING_OUTER_MIN = 12
RING_OUTER_MAX = 240
# Тонкие «5» и «7» дают 6–11 золотых точек, листва — до 2.
RING_INNER_MIN = 6
RING_INNER_MAX = 70
# Защита «золото над кольцом» выключена 6 декабря 2026: тёплый фон
# рекламы (лампы, оранжевая заливка) давал над настоящим кольцом 81–2236
# точек и кольцо пропускалось. Горшок и закаты теперь отсекают «Ещё» и
# тёмный круг. По 2538 кадрам архива: +11 колец, все реклама, ложных 0.
# Вернуть — поставить 80.
GOLD_ABOVE_MAX = 1_000_000
# Текст слева от кольца: окно x 816–881 (+сдвиг). Белая «Далее» в нём
# бывает — всё до её правого края вместе со скруглением отрезается
# (прежнее окно 790–875 с «Далее» просто браковало кольцо). В остатке
# от 20 px: «Ещё», а без слова — хвост «Отправить на …». Одна строка
# (до 14 рядов), хотя бы 6 колонок от 2 точек, пустая колонка между
# буквами, у кольца 2 пустые колонки. Белый здесь > 200, а не > 220:
# на тёплом фоне (Pegasus) сглаженные буквы «Ещё» — 222–232, при > 220
# от них оставалось 3 «буквы» из 6, и кольцо «Ещё 3» не засчитывалось.
ESCHE_X0 = 816
ESCHE_X1 = 881
ESCHE_WIDTH_MIN = 20
ESCHE_MIN = 20
ESCHE_MAX = 160
ESCHE_COLUMN_MAX = 20
ESCHE_STROKE = 2
ESCHE_STROKES = 6
ESCHE_ROW_MAX = 14
# Под цифрой тёмный круг: забор, вывески и рубашки его не дают.
RING_DARK_MIN = 0.25
# Все окна ниже заданы в кадре 960×540, по нему же строятся маски.
FRAME_SIZE = (960, 540)
BAND_TOP = 400
BAND_BOTTOM = 515
COOLDOWN_S = 120
# После подтверждённой рекламы пишем всю дугу, не только кадр фразы.
# 8 пустых кадров — пауза между роликом и «Далее», не конец серии.
FRAME_CAP = 90
REEL_GAP = 8
# Конец рекламы для громкости: столько кадров подряд без кольца, кнопки
# и левой надписи — или без кольца и кнопки, если надпись горит ложно.
# По 32 сериям 6 декабря 2026: ложных концов 0, возврат через 3 кадра
# (~6 с) после последней плашки в 23 из 26, через 5 — в трёх.
AD_END_EMPTY = 3
AD_END_NOCONTROL = 5
# Нажали «Пропустить» или ролик кончился: кадр назад была кнопка, а теперь
# пусто (часто чёрный кадр перехода) — конец сразу, не ждём AD_END_EMPTY.
# По 33 сериям: ложных концов 0, возврат через 1 кадр (~2 с) в 26 из 27.
ZONE = ZoneInfo("Asia/Yekaterinburg")


def main() -> None:
    try:
        if len(sys.argv) == 2 and sys.argv[1] == "clear":
            STATE.unlink(missing_ok=True)
            print("cleared")
            return
        if len(sys.argv) == 2 and sys.argv[1] == "mark":
            print(mark())
            return
        if len(sys.argv) == 3 and sys.argv[1] == "file":
            image = Image.open(sys.argv[2])
            _tight, label, shown, _btn, _arc = signals(image)
            if label and shown:
                print("both")
            elif _tight:
                print("left")
            elif shown:
                print("control")
            else:
                print("no")
            return
        if len(sys.argv) != 2:
            print("skip")
            return
        # Автоматизация дописывает к ссылке « shot=<с>» — сколько ТВ делал снимок.
        words = sys.argv[1].split()
        shot_s = next((number(w[5:]) for w in words if w.startswith("shot=")), None)
        url = next((w for w in words if not w.startswith("shot=")), "")
        started = time.monotonic()
        blob = fetch(url)
        note_stall(url, shot_s, time.monotonic() - started, blob is not None)
        if blob is None:
            print("skip")
            return
        print(decide(blob))
    except Exception as exc:
        print(f"skip {type(exc).__name__}")


def number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def stall_line(line: str) -> None:
    try:
        if STALLS.exists() and STALLS.stat().st_size > STALLS_MAX:
            STALLS.replace(STALLS.with_suffix(".log.1"))
        with STALLS.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
    except OSError:
        pass


def note_stall(url: str, shot_s: float | None, fetch_s: float, ok: bool) -> None:
    if ok and (shot_s or 0) + fetch_s < STALL_S:
        return
    why = "ok" if ok else ("no-uri" if not url.strip() else "no-jpg")
    shot = "?" if shot_s is None else f"{shot_s:.1f}"
    stamp = datetime.now(ZONE).strftime("%Y-%m-%d %H:%M:%S")
    stall_line(f"{stamp} shot={shot} fetch={fetch_s:.1f} {why}")
    try:
        STALL_PENDING.write_text(f"{time.time():.1f}", encoding="utf-8")
    except OSError:
        pass


def stall_next(seen: str) -> None:
    """Вердикт первого удачного кадра после провала."""
    try:
        since = float(STALL_PENDING.read_text(encoding="utf-8"))
        STALL_PENDING.unlink()
    except (OSError, ValueError):
        return
    stall_line(f"    next {seen} +{max(0.0, time.time() - since):.1f}s")


def fetch(url: str) -> bytes | None:
    url = url.strip()
    if not url.startswith(URL_PREFIX) or ":3001/" not in url:
        return None
    if any(ch.isspace() for ch in url):
        return None
    blob = download(url)
    if not blob or len(blob) > MAX_BYTES or not blob.startswith(b"\xff\xd8"):
        return None
    return blob


def download(url: str) -> bytes:
    """Кадр с телевизора. curl вместо ssl + urllib: импорт этих модулей
    стоил ~0,2 с на каждом кадре, а скрипт запускается заново каждый раз."""
    curl = shutil.which("curl")
    if curl:
        done = subprocess.run(
            [
                curl, "-sk", "--proto", "=https", "--max-time", "8",
                "--max-filesize", str(MAX_BYTES), "-o", "-", url,
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return done.stdout if done.returncode == 0 else b""
    import ssl
    import urllib.request

    ctx = ssl._create_unverified_context()
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=8, context=ctx) as response:
        return response.read(MAX_BYTES + 1)


class Masks:
    """Нижняя полоса кадра как маски 0/255. Подсчёт точек — в C, не по пикселю.

    white — все каналы > 220 (кнопка, «Ещё»), white200 — > 200 (левая
    надпись), gold — цвет кольца, dark — все каналы < 70 (круг под цифрой).
    Координаты окон — в кадре 960×540.
    """

    def __init__(self, image: Image.Image) -> None:
        image = image.convert("RGB")
        if image.size != FRAME_SIZE:
            image = image.resize(FRAME_SIZE)
        band = image.crop((0, BAND_TOP, FRAME_SIZE[0], BAND_BOTTOM))
        red, green, blue = band.split()

        def over(channel: Image.Image, limit: int) -> Image.Image:
            return channel.point(lambda v: 255 if v > limit else 0)

        def under(channel: Image.Image, limit: int) -> Image.Image:
            return channel.point(lambda v: 255 if v < limit else 0)

        def both(*masks: Image.Image) -> Image.Image:
            out = masks[0]
            for mask in masks[1:]:
                out = ImageChops.multiply(out, mask)
            return out

        self.white = both(over(red, 220), over(green, 220), over(blue, 220))
        self.white200 = both(over(red, 200), over(green, 200), over(blue, 200))
        self.gold = both(
            over(red, 160),
            green.point(lambda v: 255 if 100 < v < 220 else 0),
            under(blue, 150),
            over(ImageChops.subtract(red, green), 0),
            over(ImageChops.subtract(green, blue), 25),
        )
        self.dark = both(under(red, 70), under(green, 70), under(blue, 70))
        # Текст на белой кнопке: яркость < 110.
        self.ink = under(band.convert("L"), 110)

    @staticmethod
    def count(mask: Image.Image, x0: int, x1: int, y0: int, y1: int) -> int:
        if x1 <= x0 or y1 <= y0:
            return 0
        box = (x0, y0 - BAND_TOP, x1, y1 - BAND_TOP)
        return mask.crop(box).histogram()[255]

    @staticmethod
    def columns(mask: Image.Image, x0: int, x1: int, y0: int, y1: int) -> list[int]:
        width = x1 - x0
        data = mask.crop((x0, y0 - BAND_TOP, x1, y1 - BAND_TOP)).tobytes()
        cols = [0] * width
        for i, value in enumerate(data):
            if value:
                cols[i % width] += 1
        return cols

    @staticmethod
    def rows(mask: Image.Image, x0: int, x1: int, y0: int, y1: int) -> int:
        width = x1 - x0
        data = mask.crop((x0, y0 - BAND_TOP, x1, y1 - BAND_TOP)).tobytes()
        return sum(1 for i in range(0, len(data), width) if any(data[i:i + width]))


def measure(masks: Masks) -> tuple[bool, int]:
    # Три колонки по 20 px в окне x 40–100, y 470–510.
    columns = [masks.count(masks.white200, x, x + 20, 470, 510) for x in (40, 60, 80)]
    white = sum(columns)
    filled = sum(1 for count in columns if COLUMN_MIN <= count <= COLUMN_MAX)
    return WHITE_MIN <= white <= WHITE_MAX and filled >= 2, white


def text_run(masks: Masks) -> bool:
    """Слово правее белой иконки приложения. Сплошные полоски не считаются."""
    columns = [
        masks.count(masks.white200, x, x + 20, 470, 510) for x in range(40, 180, 20)
    ]
    index = 0
    while index < len(columns):
        if not (COLUMN_MIN <= columns[index] <= COLUMN_MAX):
            index += 1
            continue
        total = columns[index]
        run = 1
        nxt = index + 1
        while nxt < len(columns) and COLUMN_MIN <= columns[nxt] <= COLUMN_MAX:
            total += columns[nxt]
            run += 1
            nxt += 1
        if run >= 2 and WHITE_MIN <= total <= TEXT_RUN_MAX:
            return True
        index = nxt
    return False


def signals(image: Image.Image) -> tuple[bool, bool, bool, bool, bool]:
    masks = Masks(image)
    tight, _white = measure(masks)
    btn = buttons(masks)
    arc = ring(masks)
    shown = btn or arc
    # Широкий поиск слова включается только вместе с кольцом или кнопкой.
    label = tight or (shown and text_run(masks))
    return tight, label, shown, btn, arc


def buttons(masks: Masks) -> bool:
    """Кнопка «Пропустить»: на обычном месте или левее (раскладка с QR)."""
    y0, y1 = 472, 512
    band = y1 - y0
    width = FRAME_SIZE[0]
    # Суммы по колонкам один раз, окна — разностью префиксных сумм.
    white = [0]
    for value in masks.columns(masks.white, 0, width, y0, y1):
        white.append(white[-1] + value)
    ink = [0]
    for value in masks.columns(masks.ink, 0, width, 482, 496):
        ink.append(ink[-1] + value)

    def white_in(x0: int, x1: int) -> int:
        return white[max(0, min(width, x1))] - white[max(0, min(width, x0))]

    def at(x: int) -> bool:
        pill = sum(
            1
            for x0 in range(x, x + 100, 10)
            if PILL_LO * band * 10 <= white_in(x0, x0 + 10) <= PILL_HI * band * 10
        )
        return (
            pill >= PILL_NEED
            and white_in(x + 112, x + 140) < 0.25 * band * 28
            and white_in(x - 40, x - 12) < 0.45 * band * 28
            and ink[x + 90] - ink[x + 10] >= PILL_INK_MIN
            and pill_shape(masks, x)
        )

    if at(PILL_X_HOME):
        return True
    return any(at(x) for x in range(PILL_X_HOME - PILL_X_STEP, PILL_X_MIN - 1, -PILL_X_STEP))


def pill_shape(masks: Masks, x: int) -> bool:
    """Белая «таблетка» с краями. Верх и низ — первая и последняя сплошные
    строки (белого ≥ PILL_ROW_SOLID); между ними нет пустых строк (текст
    «Пропустить» оставляет 30–40 % белого); высота PILL_ROWS; через строку
    над и под кнопкой белого не больше PILL_EDGE (на светлом фоне над кнопкой
    бывает 30–40 %). Газета, окна, стены и тарелки (13 ложных кнопок при
    поиске по всей полосе) так не выглядят."""
    x0, x1 = x + 10, x + 90
    y0, y1 = PILL_Y_MIN, BAND_BOTTOM
    data = masks.white.crop((x0, y0 - BAND_TOP, x1, y1 - BAND_TOP)).tobytes()
    width = x1 - x0
    frac = [
        sum(1 for v in data[i:i + width] if v) / width
        for i in range(0, len(data), width)
    ]
    solid = [row for row, value in enumerate(frac) if value >= PILL_ROW_SOLID]
    if not solid:
        return False
    top, bottom = solid[0], solid[-1]
    if not PILL_ROWS[0] <= bottom - top + 1 <= PILL_ROWS[1]:
        return False
    if top < 2 or bottom + 2 >= len(frac):
        return False
    if min(frac[top:bottom + 1]) < PILL_ROW_TEXT:
        return False
    # Строка у самого края сглажена (до 60 % белого) — смотрим через одну.
    return frac[top - 2] <= PILL_EDGE and frac[bottom + 2] <= PILL_EDGE


def ring(masks: Masks) -> bool:
    return any(ring_at(masks, dx) for dx in RING_SHIFTS)


def ring_at(masks: Masks, dx: int) -> bool:
    gold = masks.gold
    outer = masks.count(gold, 878 + dx, 930 + dx, 462, 512)
    inner = masks.count(gold, 896 + dx, 914 + dx, 476, 498)
    above = masks.count(gold, 878 + dx, 930 + dx, 400, 460)
    if not (
        RING_OUTER_MIN <= outer <= RING_OUTER_MAX
        and RING_INNER_MIN <= inner <= RING_INNER_MAX
        and above <= GOLD_ABOVE_MAX
    ):
        return False
    x0, x1, y0, y1 = ESCHE_X0 + dx, ESCHE_X1 + dx, 468, 510
    cols = masks.columns(masks.white200, x0, x1, y0, y1)
    solid = [i for i, count in enumerate(cols) if count > ESCHE_COLUMN_MAX]
    if solid:
        # Пилюля «Далее» и её скругление до первой пустой колонки.
        cut = solid[-1] + 1
        while cut < len(cols) and cols[cut]:
            cut += 1
        cols = cols[cut:]
        x0 += cut
    if len(cols) < ESCHE_WIDTH_MIN:
        return False
    total = sum(cols)
    if not (ESCHE_MIN <= total <= ESCHE_MAX) or max(cols) > ESCHE_COLUMN_MAX:
        return False
    if sum(cols[-2:]) > 2:
        return False
    if sum(1 for count in cols if count >= ESCHE_STROKE) < ESCHE_STROKES:
        return False
    # Между буквами есть пустая колонка. Ровная полоса края её не даёт.
    lit = [i for i, count in enumerate(cols) if count >= ESCHE_STROKE]
    if not any(cols[i] == 0 for i in range(lit[0], lit[-1])):
        return False
    if masks.rows(masks.white200, x0, x1, y0, y1) > ESCHE_ROW_MAX:
        return False
    dark = masks.count(masks.dark, 886 + dx, 922 + dx, 470, 504)
    return dark >= RING_DARK_MIN * 36 * 34


def verdict(left: bool, btn: bool, arc: bool) -> str:
    """Строка для frames.log: left/gap и, если есть, button или ring."""
    kind = "button" if btn else ("ring" if arc else "")
    return f"{'left' if left else 'gap'} {kind}".strip()


def decide(blob: bytes) -> str:
    image = Image.open(BytesIO(blob))
    tight, label, shown, btn, arc = signals(image)
    seen = verdict(tight or label, btn, arc)
    stall_next(seen)
    remember(blob, seen)
    word = step(blob, tight, label, shown, btn, arc)
    volume = track_ad(shown, tight or label, btn)
    if volume:
        word = f"{word} {volume}"
    mark_frame(blob, seen, word)
    return word


def track_ad(shown: bool, left: bool, btn: bool = False) -> str:
    """Признак «реклама на экране» для громкости: duck, end или ""."""
    state = load_state()
    on = bool(state.get("ad_on"))
    empty = int(state.get("ad_empty") or 0)
    nocontrol = int(state.get("ad_nocontrol") or 0)
    skip = bool(state.get("ad_btn"))
    change = ""
    if shown:
        if not on:
            change = "duck"
        on, empty, nocontrol = True, 0, 0
    elif on:
        nocontrol += 1
        empty = empty + 1 if not left else 0
        skipped = skip and nocontrol == 1 and empty == 1
        if skipped or empty >= AD_END_EMPTY or nocontrol >= AD_END_NOCONTROL:
            on, empty, nocontrol = False, 0, 0
            change = "end"
    state.update(
        ad_on=on, ad_empty=empty, ad_nocontrol=nocontrol, ad_btn=on and btn
    )
    try:
        STATE.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass
    return change


def step(
    blob: bytes, tight: bool, label: bool, shown: bool, btn: bool, arc: bool
) -> str:
    now = time.time()
    state = load_state()
    cool_until = float(state.get("cool_until") or 0)
    wait_gap = bool(state.get("wait_gap"))
    phase = state.get("phase") or "idle"
    session = str(state.get("session") or "")
    index = int(state.get("index") or 0)
    miss = int(state.get("miss") or 0)
    said_press = bool(state.get("said_press"))

    if phase == "reel" and session:
        index = store(blob, session, index, tight or label, btn, arc)
        if not (label or shown or tight):
            miss += 1
        else:
            miss = 0
        say_press = btn and not said_press
        if say_press:
            said_press = True
        ending = index >= FRAME_CAP or miss >= REEL_GAP
        if ending:
            save_state(cool_until, bool(label), "idle", "", 0, 0, False)
        else:
            save_state(cool_until, True, "reel", session, index, miss, said_press)
        return "press" if say_press else "keep"

    if now < cool_until:
        save_state(cool_until, bool(label), "idle", "", 0, 0, False)
        return "cool"

    if wait_gap and phase != "armed":
        if label:
            save_state(0, True, "idle", "", 0, 0, False)
            return "hold"
        wait_gap = False

    # Кольцо или «Пропустить». Левая надпись старт не держит и не
    # открывает серию сама: на рубашках и подписях она зажигается
    # без плашки плеера.
    if shown:
        if not session:
            session = datetime.now(ZONE).strftime("%Y%m%d-%H%M%S")
        flush_pre(session)
        index = store(blob, session, index, tight or label, btn, arc)
        save_state(now + COOLDOWN_S, True, "reel", session, index, 0, btn)
        return "startpress" if btn else "start"

    if phase == "armed" and session:
        index = store(blob, session, index, tight, btn, arc)
        if not tight:
            miss += 1
            if miss >= 2 or index >= FRAME_CAP:
                save_state(0, False, "idle", "", 0, 0, False)
                return "no"
            save_state(0, False, "armed", session, index, miss, False)
            return "left"
        if index >= FRAME_CAP:
            save_state(0, False, "idle", "", 0, 0, False)
            return "no"
        save_state(0, False, "armed", session, index, 0, False)
        return "left"

    save_state(0, False, "idle", "", 0, 0, False)
    return "no"


def load_state() -> dict:
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(
    cool_until: float,
    wait_gap: bool,
    phase: str,
    session: str,
    index: int,
    miss: int,
    said_press: bool,
) -> None:
    # Поля громкости (ad_*) ведёт track_ad, здесь их только переносим.
    keep = {k: v for k, v in load_state().items() if k.startswith("ad_")}
    STATE.write_text(
        json.dumps(
            {
                "cool_until": cool_until,
                "wait_gap": wait_gap,
                "phase": phase,
                "session": session,
                "index": index,
                "miss": miss,
                "said_press": said_press,
                **keep,
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )


def store(
    blob: bytes,
    session: str,
    index: int,
    left: bool,
    btn: bool,
    arc: bool,
) -> int:
    index += 1
    try:
        folder = LIVE / session
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{index:02d}.jpg").write_bytes(blob)
        clock = datetime.now(ZONE).strftime("%H:%M:%S")
        with (folder / "frames.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{index:02d} {verdict(left, btn, arc)} {clock}\n")
    except OSError:
        pass
    return index


# Имя кадра пребуфера: <unix-время>_<вердикт>.jpg, вердикт через «-»
# (left-ring, gap). Так вердикт живого опроса доезжает до папки.
def pre_files() -> list[tuple[float, str, Path]]:
    found = []
    for path in PRE.glob("*.jpg"):
        stamp, _, seen = path.stem.partition("_")
        try:
            found.append((float(stamp), seen.replace("-", " ") or "?", path))
        except ValueError:
            path.unlink(missing_ok=True)
    found.sort()
    return found


def remember(blob: bytes, seen: str) -> None:
    try:
        PRE.mkdir(parents=True, exist_ok=True)
        now = time.time()
        (PRE / f"{now:.3f}_{seen.replace(' ', '-')}.jpg").write_bytes(blob)
        fresh = []
        for stamp, _seen, path in pre_files():
            if now - stamp > PRE_MAX_AGE_S:
                path.unlink(missing_ok=True)
            else:
                fresh.append(path)
        for path in fresh[:-PRE_KEEP]:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def copy_pre(folder: Path, frames: list[tuple[float, str, Path]]) -> int:
    """Пребуфер в папку как p01.jpg… с метками before в frames.log."""
    if not frames:
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    copied = 0
    with (folder / "frames.log").open("a", encoding="utf-8") as handle:
        for stamp, seen, path in frames:
            try:
                blob = path.read_bytes()
            except OSError:
                continue
            copied += 1
            (folder / f"p{copied:02d}.jpg").write_bytes(blob)
            clock = datetime.fromtimestamp(stamp, ZONE).strftime("%H:%M:%S")
            handle.write(f"p{copied:02d} before {seen} {clock}\n")
    return copied


def flush_pre(session: str) -> None:
    try:
        # Последний кадр пребуфера — текущий, он ляжет в серию как 01.
        copy_pre(LIVE / session, pre_files()[:-1])
    except OSError:
        pass


def mark() -> str:
    """Ручная пометка: пребуфер сейчас, следующие кадры — из живого опроса."""
    now = time.time()
    session = datetime.now(ZONE).strftime("%Y%m%d-%H%M%S")
    folder = MARKS / session
    folder.mkdir(parents=True, exist_ok=True)
    frames = [item for item in pre_files() if now - item[0] <= PRE_MAX_AGE_S]
    copied = copy_pre(folder, frames)
    MARK_STATE.write_text(
        json.dumps({"session": session, "until": now + MARK_AFTER_S, "index": 0}),
        encoding="utf-8",
    )
    return f"marked {session} pre={copied}"


def mark_frame(blob: bytes, seen: str, word: str) -> None:
    try:
        state = json.loads(MARK_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    try:
        session = str(state["session"])
        if time.time() > float(state["until"]):
            MARK_STATE.unlink(missing_ok=True)
            return
        index = int(state.get("index") or 0) + 1
        folder = MARKS / session
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{index:02d}.jpg").write_bytes(blob)
        clock = datetime.now(ZONE).strftime("%H:%M:%S")
        with (folder / "frames.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{index:02d} {seen} {word} {clock}\n")
        state["index"] = index
        MARK_STATE.write_text(json.dumps(state), encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError):
        pass


if __name__ == "__main__":
    main()
