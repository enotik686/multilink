# Рекламные ролики Multilink (9:16 и 16:9) и обложки.
#   python make_promo.py <папка_вывода> [preview]
# Кадры рисуются PIL и подаются в ffmpeg (пакет imageio-ffmpeg).
import math
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FPS = 30
FONTS = r"C:\Windows\Fonts"
BG = (15, 17, 21)
CARD = (24, 27, 34)
CARD2 = (32, 36, 45)
FG = (238, 240, 244)
MUTED = (138, 145, 160)
GRID = (38, 42, 51)
ACCENT = (79, 140, 255)
DOWN = (54, 211, 153)
ORANGE = (255, 159, 67)
PURPLE = (180, 124, 255)
RED = (255, 92, 108)

LINKS = [  # имя, цвет, МБ/с — иллюстрация: кабель 20, вместе 50
    ("Ethernet (кабель)", ACCENT, 20.0),
    ("iPhone — Wi-Fi", DOWN, 17.0),
    ("iPhone — USB", ORANGE, 13.0),
]
TOTAL = sum(l[2] for l in LINKS)

SCENES = [  # (имя, длительность, с)
    ("hook", 3.6),
    ("merge", 4.2),
    ("app", 8.5),
    ("apps", 5.2),
    ("game", 3.8),
    ("cta", 4.7),
]
FADE = 0.35

_fc = {}


def F(size, w="b"):
    name = {"b": "seguibl.ttf", "sb": "seguisb.ttf", "r": "segoeui.ttf", "l": "segoeuisl.ttf"}[w]
    key = (name, int(size))
    if key not in _fc:
        _fc[key] = ImageFont.truetype(os.path.join(FONTS, name), int(size))
    return _fc[key]


def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def ease(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def ease_back(x):
    x = clamp(x)
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


def mix(c1, c2, k):
    return tuple(int(a + (b - a) * k) for a, b in zip(c1, c2))


# ------------------------------------------------------------------ язык ролика (ru / en)

LANG = "ru"
EN = {
    "Ethernet (кабель)": "Ethernet (cable)",
    "приём, МБ/с": "download, MB/s",
    "Игра качается": "Game download",
    "по 3 часа?": "takes 3 hours?",
    "Загрузка игры": "Downloading game",
    "осталось: 2 ч 47 мин": "time left: 2 h 47 min",
    "У тебя есть кабель": "Got a cable connection",
    "и телефон с интернетом?": "and a phone with data?",
    "Кабель": "Cable",
    "Телефон": "Phone",
    "Качай через всё сразу": "Download through all at once",
    "Multilink объединяет": "Multilink combines",
    "все подключения": "all your connections",
    "скорость зависит от твоих подключений": "speed depends on your connections",
    "Торренты": "Torrents",
    "Облака": "Cloud storage",
    "Браузер": "Browser",
    "+ любая программа": "+ any program",
    "Ускоряет само,": "Speeds up on its own,",
    "без настроек": "zero setup",
    "Браузер и всё остальное тоже быстрее": "Your browser and everything else, too",
    "Игровой режим": "Game mode",
    "игры идут через канал с меньшим пингом": "games use the connection with the lowest ping",
    "выбирается автоматически": "picked automatically",
    "Бесплатно · открытый код · Windows 10/11": "Free · open source · Windows 10/11",
    "ссылка в описании": "link in the description",
    "Загрузки": "Downloads",
    "кабель + телефон = одна загрузка": "cable + phone = one download",
    "Бесплатно · Windows": "Free · Windows",
    "кабель + телефон": "cable + phone",
    "= одна загрузка": "= one download",
    "Multilink · бесплатно": "Multilink · free",
}
EN_PARTS = [("Было  ", "Before  "), ("Стало  ", "Now  "), ("МБ/с", "MB/s"), (" мс", " ms")]


def T(s):
    if LANG == "ru":
        return s
    s = EN.get(s, s)
    for a, b in EN_PARTS:
        s = s.replace(a, b)
    return s


def appear(t, start, dur=0.45):
    return ease((t - start) / dur)


# ------------------------------------------------------------------ примитивы

def text(img, xy, s, font, fill=FG, alpha=1.0, anchor="mm", dy=0.0):
    if alpha <= 0.01:
        return
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((xy[0], xy[1] + dy), T(s), font=font, fill=fill + (int(255 * alpha),), anchor=anchor)
    img.alpha_composite(layer)


def rrect(img, box, r, fill, alpha=1.0, outline=None, width=0):
    if alpha <= 0.01:
        return
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    a = int(255 * alpha)
    d.rounded_rectangle(box, r, fill=fill + (a,), outline=(outline + (a,)) if outline else None, width=width)
    img.alpha_composite(layer)


def glow(img, center, radius, color, strength=0.35):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x, y = center
    d.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color + (int(255 * strength),))
    layer = layer.filter(ImageFilter.GaussianBlur(radius * 0.45))
    img.alpha_composite(layer)


def logo(size, on=True):
    """Значок Multilink (как в трее), сглаженный."""
    s = 8
    im = Image.new("RGBA", (64 * s, 64 * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c1, c2 = (DOWN, ACCENT) if on else ((140, 140, 140), (100, 100, 100))
    d.line([(10 * s, 46 * s), (32 * s, 14 * s)], fill=c1, width=9 * s)
    d.line([(54 * s, 46 * s), (32 * s, 14 * s)], fill=c2, width=9 * s)
    d.ellipse([22 * s, 4 * s, 42 * s, 24 * s], fill=(255, 255, 255))
    d.ellipse([2 * s, 38 * s, 20 * s, 56 * s], fill=c1)
    d.ellipse([44 * s, 38 * s, 62 * s, 56 * s], fill=c2)
    return im.resize((size, size), Image.LANCZOS)


def paste_alpha(img, im, xy, alpha):
    if alpha <= 0.01:
        return
    if alpha < 1:
        im = im.copy()
        im.putalpha(im.getchannel("A").point(lambda v: int(v * alpha)))
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    layer.paste(im, (int(xy[0]), int(xy[1])), im)
    img.alpha_composite(layer)


def down_arrow(img, cx, cy, size, color, alpha=1.0):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    a = int(255 * alpha)
    d.polygon([(cx - size, cy - size * 0.55), (cx + size, cy - size * 0.55), (cx, cy + size * 0.75)], fill=color + (a,))
    img.alpha_composite(layer)


def background(W, H, t):
    img = Image.new("RGBA", (W, H), BG + (255,))
    # медленно плавающие цветные пятна
    glow(img, (W * (0.2 + 0.05 * math.sin(t * 0.4)), H * 0.18), min(W, H) * 0.45, ACCENT, 0.16)
    glow(img, (W * (0.85 + 0.04 * math.cos(t * 0.3)), H * 0.85), min(W, H) * 0.5, DOWN, 0.10)
    return img


# ------------------------------------------------------------------ окно программы (стилизованное)

def speed_at(i, t, start):
    """Скорость канала i в момент t (сцена окна): разгон и лёгкое «дыхание»."""
    _, _, target = LINKS[i]
    k = ease((t - start - i * 0.35) / 1.6)
    wob = 1 + 0.045 * math.sin(t * 2.3 + i * 1.7) + 0.025 * math.sin(t * 5.1 + i)
    return target * k * wob


def draw_app(img, box, t, alpha=1.0, start=0.0):
    x0, y0, x1, y1 = box
    w = x1 - x0
    u = w / 600.0                                    # масштаб: окно задумано шириной 600
    rrect(img, box, int(28 * u), CARD, alpha, outline=GRID, width=max(1, int(2 * u)))
    pad = 26 * u
    # шапка
    paste_alpha(img, logo(int(44 * u)), (x0 + pad, y0 + pad), alpha)
    text(img, (x0 + pad + 56 * u, y0 + pad + 22 * u), "Multilink", F(30 * u, "b"), FG, alpha, "lm")
    speeds = [speed_at(i, t, start) for i in range(len(LINKS))]
    total = sum(speeds)
    down_arrow(img, x1 - pad - 205 * u, y0 + pad + 24 * u, 11 * u, DOWN, alpha)
    text(img, (x1 - pad, y0 + pad + 22 * u), f"{total:4.1f} МБ/с", F(34 * u, "b"), FG, alpha, "rm")
    # переключатель «включено»
    # график
    gy0 = y0 + 100 * u
    gy1 = gy0 + 150 * u
    rrect(img, (x0 + pad, gy0, x1 - pad, gy1), int(16 * u), CARD2, alpha)
    text(img, (x0 + pad + 14 * u, gy0 + 18 * u), "приём, МБ/с", F(15 * u, "r"), MUTED, alpha, "lm")
    gx0, gx1 = x0 + pad + 10 * u, x1 - pad - 10 * u
    py0, py1 = gy0 + 34 * u, gy1 - 10 * u
    n = 90
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    span = 6.0                                        # секунд на графике
    vmax = TOTAL * 1.25
    base = [0.0] * n
    tops = []
    for i in range(len(LINKS)):
        vals = []
        for j in range(n):
            tt = t - span + span * j / (n - 1)
            vals.append(base[j] + (speed_at(i, tt, start) if tt >= start else 0))
        tops.append(vals)
        base = vals
    prev = [0.0] * n
    for i, vals in enumerate(tops):
        pts = [(gx0 + (gx1 - gx0) * j / (n - 1), py1 - (py1 - py0) * v / vmax) for j, v in enumerate(vals)]
        low = [(gx0 + (gx1 - gx0) * j / (n - 1), py1 - (py1 - py0) * v / vmax) for j, v in enumerate(prev)]
        d.polygon(pts + low[::-1], fill=LINKS[i][1] + (int(200 * alpha),))
        prev = vals
    img.alpha_composite(layer)
    # карточки каналов
    cy = gy1 + 18 * u
    ch = 92 * u
    for i, (name, color, _) in enumerate(LINKS):
        a = alpha * appear(t, start + 0.15 + i * 0.25, 0.5)
        dy = (1 - a) * 30 * u if alpha >= 1 else 0
        top = cy + i * (ch + 12 * u) + dy
        rrect(img, (x0 + pad, top, x1 - pad, top + ch), int(16 * u), CARD2, a)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse([x0 + pad + 16 * u, top + 22 * u, x0 + pad + 30 * u, top + 36 * u],
                                      fill=color + (int(255 * a),))
        img.alpha_composite(layer)
        text(img, (x0 + pad + 42 * u, top + 29 * u), name, F(20 * u, "sb"), FG, a, "lm")
        v = speeds[i]
        down_arrow(img, x1 - pad - 140 * u, top + 30 * u, 8 * u, DOWN, a)
        text(img, (x1 - pad - 16 * u, top + 29 * u), f"{v:4.1f} МБ/с", F(21 * u, "b"), FG, a, "rm")
        # полоса доли
        bx0, bx1 = x0 + pad + 16 * u, x1 - pad - 16 * u
        by = top + 62 * u
        rrect(img, (bx0, by, bx1, by + 10 * u), int(5 * u), GRID, a)
        frac = clamp(v / (TOTAL * 0.75))
        if frac > 0.02:
            rrect(img, (bx0, by, bx0 + (bx1 - bx0) * frac, by + 10 * u), int(5 * u), color, a)
    return total


def app_height(w):
    u = w / 600.0
    return int((100 + 150 + 18 + 3 * 92 + 2 * 12 + 26) * u)


# ------------------------------------------------------------------ сцены

def scene_hook(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    cx = W / 2
    a1 = appear(t, 0.0)
    text(img, (cx, H * (0.34 if V else 0.30)), "Игра качается", F(96 * s), FG, a1, dy=(1 - a1) * 40 * s)
    text(img, (cx, H * (0.34 if V else 0.30) + 115 * s), "по 3 часа?", F(96 * s), RED, appear(t, 0.35),
         dy=(1 - appear(t, 0.35)) * 40 * s)
    # медленная загрузка
    a = appear(t, 0.9)
    bw = (W * 0.78) if V else (W * 0.5)
    bx0 = cx - bw / 2
    by = H * (0.55 if V else 0.62)
    rrect(img, (bx0, by, bx0 + bw, by + 150 * s), int(26 * s), CARD, a)
    text(img, (bx0 + 32 * s, by + 46 * s), "Загрузка игры", F(34 * s, "sb"), FG, a, "lm")
    prog = 0.08 + 0.05 * clamp((t - 0.9) / 2.7)
    text(img, (bx0 + bw - 32 * s, by + 46 * s), f"{prog * 100:.0f}%", F(34 * s, "sb"), MUTED, a, "rm")
    rrect(img, (bx0 + 32 * s, by + 88 * s, bx0 + bw - 32 * s, by + 108 * s), int(10 * s), GRID, a)
    rrect(img, (bx0 + 32 * s, by + 88 * s, bx0 + 32 * s + (bw - 64 * s) * prog, by + 108 * s), int(10 * s),
          ACCENT, a)
    text(img, (cx, by + 210 * s), "осталось: 2 ч 47 мин", F(40 * s, "r"), MUTED, appear(t, 1.6))


def scene_merge(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    cx = W / 2
    title_y = H * (0.17 if V else 0.15)
    a = appear(t, 0)
    text(img, (cx, title_y), "У тебя есть кабель", F(78 * s), FG, a, dy=(1 - a) * 30 * s)
    a = appear(t, 0.3)
    text(img, (cx, title_y + 95 * s), "и телефон с интернетом?", F(78 * s), FG, a, dy=(1 - a) * 30 * s)
    labels = [("Кабель", ACCENT), ("Wi-Fi", DOWN), ("Телефон", ORANGE)]
    if V:
        xs = [W * 0.2, W * 0.5, W * 0.8]
        ly = H * 0.40
        ty = H * 0.70
    else:
        xs = [W * 0.3, W * 0.5, W * 0.7]
        ly = H * 0.47
        ty = H * 0.80
    lw, lh = 260 * s, 92 * s
    # линии к значку
    k = ease((t - 1.6) / 1.2)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for (name, color), x in zip(labels, xs):
        if k > 0:
            sx, sy = x, ly + lh / 2
            ex, ey = cx, ty - 70 * s
            d.line([(sx, sy), (sx + (ex - sx) * k, sy + (ey - sy) * k)], fill=color + (230,), width=int(10 * s))
    img.alpha_composite(layer)
    for i, ((name, color), x) in enumerate(zip(labels, xs)):
        a = ease_back((t - 0.8 - i * 0.2) / 0.5) if t > 0.8 + i * 0.2 else 0
        al = clamp(a)
        sc = 0.6 + 0.4 * a
        w2, h2 = lw * sc / 2, lh * sc / 2
        rrect(img, (x - w2, ly + lh / 2 - h2, x + w2, ly + lh / 2 + h2), int(lh * sc / 2), CARD2, al,
              outline=color, width=int(4 * s))
        text(img, (x, ly + lh / 2), name, F(40 * s * sc, "sb"), FG, al)
    # значок и итог
    a = appear(t, 2.5, 0.6)
    if a > 0:
        glow(img, (cx, ty), 220 * s, DOWN, 0.25 * a)
        paste_alpha(img, logo(int(150 * s)), (cx - 75 * s, ty - 75 * s), a)
        text(img, (cx, ty + 130 * s), "Качай через всё сразу", F(64 * s), DOWN, appear(t, 2.9), dy=0)


def scene_app(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    if V:
        a = appear(t, 0)
        text(img, (W / 2, H * 0.10), "Multilink объединяет", F(72 * s), FG, a, dy=(1 - a) * 30 * s)
        text(img, (W / 2, H * 0.10 + 88 * s), "все подключения", F(72 * s), FG, a, dy=(1 - a) * 30 * s)
        w = W * 0.88
        h = app_height(w)
        x0 = (W - w) / 2
        y0 = H * 0.23
        aa = appear(t, 0.2, 0.6)
        draw_app(img, (x0, y0 + (1 - aa) * 60 * s, x0 + w, y0 + h + (1 - aa) * 60 * s), t, aa, start=0.6)
        by = y0 + h + 70 * s
        cx = W / 2
    else:
        a = appear(t, 0)
        text(img, (W * 0.07, H * 0.30), "Multilink объединяет", F(60 * s), FG, a, "lm", dy=(1 - a) * 30 * s)
        text(img, (W * 0.07, H * 0.30 + 84 * s), "все подключения", F(60 * s), FG, a, "lm", dy=(1 - a) * 30 * s)
        w = H * 0.80 * 600 / (app_height(600))
        h = app_height(w)
        x0 = W * 0.93 - w
        y0 = (H - h) / 2
        aa = appear(t, 0.2, 0.6)
        draw_app(img, (x0, y0 + (1 - aa) * 60 * s, x0 + w, y0 + h + (1 - aa) * 60 * s), t, aa, start=0.6)
        by = H * 0.56
        cx = None
    # сравнение «было → стало»
    a = appear(t, 3.4, 0.6)
    if V:
        text(img, (cx, by), "Было  20 МБ/с", F(56 * s, "sb"), MUTED, a, dy=(1 - a) * 20 * s)
        a2 = appear(t, 4.0, 0.6)
        text(img, (cx, by + 90 * s), f"Стало  {TOTAL:.0f} МБ/с", F(80 * s), DOWN, a2, dy=(1 - a2) * 20 * s)
        text(img, (cx, by + 175 * s), "скорость зависит от твоих подключений", F(34 * s, "r"), MUTED,
             appear(t, 4.6))
    else:
        text(img, (W * 0.07, by), "Было  20 МБ/с", F(52 * s, "sb"), MUTED, a, "lm", dy=(1 - a) * 20 * s)
        a2 = appear(t, 4.0, 0.6)
        text(img, (W * 0.07, by + 95 * s), f"Стало  {TOTAL:.0f} МБ/с", F(80 * s), DOWN, a2, "lm",
             dy=(1 - a2) * 20 * s)
        text(img, (W * 0.07, by + 180 * s), "скорость зависит от твоих подключений", F(32 * s, "r"), MUTED,
             appear(t, 4.6), "lm")


CHIPS = ["Steam", "Epic Games", "Торренты", "Xbox / Game Pass", "Battle.net", "EA app", "Ubisoft",
         "GOG", "Riot", "Облака", "Браузер", "+ любая программа"]
CHIP_COLORS = [ACCENT, DOWN, ORANGE, PURPLE, (255, 107, 154), (34, 211, 238)]


def scene_apps(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    cx = W / 2
    ty = H * (0.18 if V else 0.17)
    a = appear(t, 0)
    text(img, (cx, ty), "Ускоряет само,", F(80 * s), FG, a, dy=(1 - a) * 30 * s)
    text(img, (cx, ty + 98 * s), "без настроек", F(80 * s), DOWN, appear(t, 0.25), dy=(1 - appear(t, 0.25)) * 30 * s)
    # раскладка плашек по строкам
    f = F(44 * s, "sb")
    padx, gap, ch = 34 * s, 22 * s, 92 * s
    maxw = W * (0.88 if V else 0.8)
    rows, row, rw = [], [], 0
    for c in CHIPS:
        cw = f.getlength(T(c)) + padx * 2
        if row and rw + gap + cw > maxw:
            rows.append((row, rw))
            row, rw = [], 0
        rw += (gap if row else 0) + cw
        row.append((c, cw))
    rows.append((row, rw))
    y = H * (0.36 if V else 0.40)
    k = 0
    for row, rw in rows:
        x = cx - rw / 2
        for c, cw in row:
            st = 0.6 + k * 0.17
            p = ease_back((t - st) / 0.45) if t > st else 0
            al = clamp(p)
            col = CHIP_COLORS[k % len(CHIP_COLORS)]
            sc = 0.7 + 0.3 * p
            mx, my = x + cw / 2, y + ch / 2
            rrect(img, (mx - cw * sc / 2, my - ch * sc / 2, mx + cw * sc / 2, my + ch * sc / 2), int(ch * sc / 2),
                  CARD2, al, outline=col, width=int(3 * s))
            text(img, (mx, my), c, F(44 * s * sc, "sb"), FG, al)
            x += cw + gap
            k += 1
        y += ch + gap
    text(img, (cx, y + 70 * s), "Браузер и всё остальное тоже быстрее", F(40 * s, "r"), MUTED, appear(t, 3.0))


def scene_game(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    cx = W / 2
    ty = H * (0.25 if V else 0.22)
    a = appear(t, 0)
    text(img, (cx, ty), "Игровой режим", F(92 * s), FG, a, dy=(1 - a) * 30 * s)
    text(img, (cx, ty + 105 * s), "игры идут через канал с меньшим пингом", F(44 * s, "r"), MUTED, appear(t, 0.3))
    rows = [("Кабель", 74, ACCENT), ("Телефон", 41, DOWN)]
    bw = W * (0.8 if V else 0.5)
    y = H * (0.45 if V else 0.50)
    for i, (name, ms, col) in enumerate(rows):
        al = appear(t, 0.8 + i * 0.3)
        top = y + i * 150 * s
        best = i == 1 and t > 1.9
        rrect(img, (cx - bw / 2, top, cx + bw / 2, top + 120 * s), int(24 * s), CARD2 if not best else mix(CARD2, DOWN, 0.18),
              al, outline=DOWN if best else None, width=int(4 * s))
        text(img, (cx - bw / 2 + 40 * s, top + 60 * s), name, F(48 * s, "sb"), FG, al, "lm")
        shown = ms * ease((t - 0.8 - i * 0.3) / 0.8)
        text(img, (cx + bw / 2 - 40 * s, top + 60 * s), f"{shown:.0f} мс", F(52 * s), DOWN if best else FG, al, "rm")
    text(img, (cx, y + 360 * s), "выбирается автоматически", F(42 * s, "r"), DOWN, appear(t, 2.1))


def scene_cta(img, t, V):
    W, H = img.size
    s = W / 1080 if V else H / 1080
    cx = W / 2
    cy = H * (0.36 if V else 0.32)
    a = appear(t, 0, 0.6)
    glow(img, (cx, cy), 260 * s, ACCENT, 0.22 * a)
    sz = int(220 * s * (0.8 + 0.2 * ease_back(t / 0.6)))
    paste_alpha(img, logo(sz), (cx - sz / 2, cy - sz / 2), a)
    text(img, (cx, cy + 200 * s), "Multilink", F(120 * s), FG, appear(t, 0.3), dy=(1 - appear(t, 0.3)) * 30 * s)
    text(img, (cx, cy + 310 * s), "Бесплатно · открытый код · Windows 10/11", F(42 * s, "sb"), DOWN, appear(t, 0.7))
    a = appear(t, 1.2)
    bw = 900 * s
    by = cy + 400 * s
    rrect(img, (cx - bw / 2, by, cx + bw / 2, by + 110 * s), int(55 * s), CARD2, a, outline=ACCENT, width=int(3 * s))
    text(img, (cx, by + 55 * s), "github.com/enotik686/multilink", F(44 * s, "sb"), FG, a)
    text(img, (cx, by + 180 * s), "ссылка в описании", F(38 * s, "r"), MUTED, appear(t, 1.8))


DRAW = {"hook": scene_hook, "merge": scene_merge, "app": scene_app, "apps": scene_apps, "game": scene_game,
        "cta": scene_cta}


def render_scene(name, t, W, H, gt):
    img = background(W, H, gt)
    DRAW[name](img, t, H > W)
    return img


def frame_at(gt, W, H):
    acc = 0.0
    for i, (name, dur) in enumerate(SCENES):
        if gt < acc + dur or i == len(SCENES) - 1:
            t = gt - acc
            img = render_scene(name, t, W, H, gt)
            # переход: на последних FADE секундах смешиваем со следующей сценой
            if i + 1 < len(SCENES) and t > dur - FADE:
                k = (t - (dur - FADE)) / FADE
                nxt = render_scene(SCENES[i + 1][0], 0.0, W, H, gt)
                img = Image.blend(img, nxt, ease(k))
            return img.convert("RGB")
        acc += dur


def duration():
    return sum(d for _, d in SCENES)


def make_video(path, W, H):
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    n = int(duration() * FPS)
    cmd = [ff, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
           "-shortest", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
           "-profile:v", "high", "-movflags", "+faststart", "-c:a", "aac", "-b:a", "128k", path]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n):
        p.stdin.write(frame_at(i / FPS, W, H).tobytes())
        if i % 150 == 0:
            print(f"  {os.path.basename(path)}: {i}/{n}", flush=True)
    p.stdin.close()
    if p.wait():
        raise SystemExit("ffmpeg failed")


# ------------------------------------------------------------------ обложки

def cover(W, H):
    V = H > W
    img = background(W, H, 1.0)
    s = W / 1080 if V else H / 720
    if V:
        cx = W / 2
        glow(img, (cx, H * 0.16), 240 * s, ACCENT, 0.25)
        paste_alpha(img, logo(int(190 * s)), (cx - 95 * s, H * 0.16 - 95 * s), 1)
        text(img, (cx, H * 0.30), "Загрузки", F(130 * s), FG)
        text(img, (cx, H * 0.30 + 145 * s), "20 → 50 МБ/с", F(140 * s), DOWN)
        text(img, (cx, H * 0.30 + 270 * s), "кабель + телефон = одна загрузка", F(46 * s, "sb"), MUTED)
        w = W * 0.74
        h = app_height(w)
        draw_app(img, ((W - w) / 2, H * 0.50, (W + w) / 2, H * 0.50 + h), 30.0, 1.0, start=0.0)
        text(img, (cx, H * 0.955), "Бесплатно · Windows", F(50 * s, "sb"), FG)
    else:
        x = W * 0.055
        text(img, (x, H * 0.20), "Загрузки", F(96 * s), FG, anchor="lm")
        text(img, (x, H * 0.20 + 112 * s), "20 → 50 МБ/с", F(84 * s), DOWN, anchor="lm")
        text(img, (x, H * 0.20 + 210 * s), "кабель + телефон", F(44 * s, "sb"), MUTED, anchor="lm")
        text(img, (x, H * 0.20 + 266 * s), "= одна загрузка", F(44 * s, "sb"), MUTED, anchor="lm")
        paste_alpha(img, logo(int(76 * s)), (x, H * 0.81), 1)
        text(img, (x + 92 * s, H * 0.81 + 38 * s), "Multilink · бесплатно", F(40 * s, "sb"), FG, anchor="lm")
        h = H * 0.76
        w = h * 600 / app_height(600)
        x1 = W * 0.96
        draw_app(img, (x1 - w, (H - h) / 2, x1, (H + h) / 2), 30.0, 1.0, start=0.0)
    return img.convert("RGB")


if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    if "en" in sys.argv[2:]:
        LANG = "en"
    if LANG == "en" and "preview" not in sys.argv:
        cover(1080, 1920).save(os.path.join(out, "Cover-vertical-1080x1920.png"))
        cover(1280, 720).save(os.path.join(out, "Cover-horizontal-1280x720.png"))
        make_video(os.path.join(out, "Multilink-EN-vertical-1080x1920.mp4"), 1080, 1920)
        make_video(os.path.join(out, "Multilink-EN-horizontal-1920x1080.mp4"), 1920, 1080)
        print("done")
    elif "preview" in sys.argv[2:]:
        acc = 0.0
        for name, dur in SCENES:
            for W, H, tag in ((1080, 1920, "v"), (1920, 1080, "h")):
                frame_at(acc + dur * 0.8, W, H).save(os.path.join(out, f"prev_{tag}_{name}.png"))
            acc += dur
        cover(1080, 1920).save(os.path.join(out, "prev_cover_v.png"))
        cover(1280, 720).save(os.path.join(out, "prev_cover_h.png"))
        print("preview ok")
    else:
        cover(1080, 1920).save(os.path.join(out, "Обложка-вертикальная-1080x1920.png"))
        cover(1280, 720).save(os.path.join(out, "Обложка-горизонтальная-1280x720.png"))
        make_video(os.path.join(out, "Multilink-вертикальный-1080x1920.mp4"), 1080, 1920)
        make_video(os.path.join(out, "Multilink-горизонтальный-1920x1080.mp4"), 1920, 1080)
        print("done")
