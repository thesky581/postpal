"""Makes the post picture: the owner's photo (or the brand colour) with a short headline and the shop's name.

Three layouts, all 1080 x 1350 (Instagram's tallest feed size):
  photo   the photo fills the picture; the headline sits on a dark fade at the bottom
  split   the photo on top, the headline on a band of the brand colour below
  card    no photo: the brand colour, a big headline and one large circle
Headlines are English for now: right-to-left Arabic needs a text-shaping library the free setup lacks.
"""
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H = 1080, 1350
FONTS = Path(__file__).parent / "fonts"
MARGIN = 84

THEMES = [  # (words in the business description, main colour, accent colour)
    (("coffee", "cafe", "café", "bakery", "karak", "tea"), "#3A2A21", "#E8B04B"),
    (("salon", "beauty", "nail", "spa", "hair", "makeup"), "#6E2A49", "#F3C1CF"),
    (("restaurant", "food", "grill", "burger", "shawarma", "kitchen", "pizza"), "#8C2A1C", "#F4C24F"),
    (("gym", "fitness", "sport", "yoga", "pilates"), "#14213D", "#FCA311"),
    (("flower", "florist", "gift", "perfume", "oud"), "#2F4B3A", "#E9C4A6"),
]
DEFAULT_THEME = ("#1F3A5F", "#F5B700")


def font(weight, size):
    return ImageFont.truetype(str(FONTS / f"Poppins-{weight}.ttf"), size)


def hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def luminance(rgb):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ink_on(rgb):
    """White or near-black text, whichever reads better on this colour."""
    light = (1.05) / (luminance(rgb) + 0.05)
    dark = (luminance(rgb) + 0.05) / (luminance((22, 22, 22)) + 0.05)
    return (255, 255, 255) if light >= dark else (22, 22, 22)


def theme(profile):
    main, accent = profile.get("main_color"), profile.get("accent_color")
    if not (main and accent):
        words = (profile.get("what", "") + " " + profile.get("name", "")).lower()
        found = next(((m, a) for keys, m, a in THEMES if any(k in words for k in keys)), DEFAULT_THEME)
        main, accent = main or found[0], accent or found[1]
    return hex_rgb(main), hex_rgb(accent)


def wrap(draw, text, fnt, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=fnt) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def fit_headline(draw, text, width, max_lines, sizes=(112, 100, 90, 80, 72, 64, 56)):
    """Biggest size at which the headline fits in max_lines lines without a word running off the edge."""
    for size in sizes:
        fnt = font("Bold", size)
        lines = wrap(draw, text, fnt, width)
        if len(lines) <= max_lines and all(draw.textlength(l, font=fnt) <= width for l in lines):
            return fnt, lines, size
    fnt = font("Bold", sizes[-1])
    lines = wrap(draw, text, fnt, width)[:max_lines]
    return fnt, lines, sizes[-1]


def draw_lines(draw, lines, fnt, size, x, bottom, fill):
    """Draws lines so the last one ends at `bottom`. Returns the top of the first line."""
    step = int(size * 1.08)
    top = bottom - step * len(lines)
    for i, line in enumerate(lines):
        draw.text((x, top + i * step), line, font=fnt, fill=fill)
    return top


def pill(draw, text, x, y, bg, fg, size=34):
    fnt = font("SemiBold", size)
    w = draw.textlength(text, font=fnt)
    pad_x, h = 26, int(size * 1.75)
    draw.rounded_rectangle((x, y, x + w + pad_x * 2, y + h), radius=h // 2, fill=bg)
    draw.text((x + pad_x, y + h / 2), text, font=fnt, fill=fg, anchor="lm")
    return h


def cover(photo, box):
    with Image.open(photo) as raw:          # closed at once, so Windows never keeps the file locked
        img = ImageOps.exif_transpose(raw).convert("RGB")
    return ImageOps.fit(img, box, method=Image.LANCZOS, centering=(0.5, 0.45))


def clean_headline(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:70] or "New this week"


def layout_for(post, has_photo):
    if not has_photo:
        return "card"
    return "split" if int(re.sub(r"\D", "", post["id"]) or 0) % 2 == 0 else "photo"


def make(post, profile, out, photo=None):
    main, accent = theme(profile)
    headline = clean_headline(post.get("headline"))
    name = re.sub(r"\s+", " ", profile.get("name") or "").strip()[:40]
    kind = layout_for(post, bool(photo))
    if kind == "photo":
        img = cover(photo, (W, H))
        fade = Image.new("L", (1, H))
        for y in range(H):  # dark fade over the bottom 55 % so white text always reads
            t = max(0.0, (y - H * 0.45) / (H * 0.55))
            fade.putpixel((0, y), int(235 * min(1.0, t) ** 1.3))
        dark = Image.new("RGB", (W, H), tuple(int(c * 0.25) for c in main))
        img = Image.composite(dark, img, fade.resize((W, H)))
        draw = ImageDraw.Draw(img)
        fnt, lines, size = fit_headline(draw, headline, W - MARGIN * 2, 3)
        top = draw_lines(draw, lines, fnt, size, MARGIN, H - MARGIN - 6, (255, 255, 255))
        if name:
            pill(draw, name, MARGIN, top - 92, accent, ink_on(accent))
    elif kind == "split":
        band = 470
        img = Image.new("RGB", (W, H), main)
        img.paste(cover(photo, (W, H - band)), (0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, H - band, W, H - band + 14), fill=accent)
        fnt, lines, size = fit_headline(draw, headline, W - MARGIN * 2, 2, sizes=(100, 90, 80, 72, 64, 56))
        draw_lines(draw, lines, fnt, size, MARGIN, H - 185, ink_on(main))
        if name:
            draw.text((MARGIN, H - 90), name, font=font("SemiBold", 36), fill=accent, anchor="ls")
    else:
        img = Image.new("RGB", (W, H), main)
        draw = ImageDraw.Draw(img)
        r = 430
        draw.ellipse((W - r * 1.25, -r * 0.55, W - r * 1.25 + r * 2, -r * 0.55 + r * 2), fill=accent)
        fnt, lines, size = fit_headline(draw, headline, W - MARGIN * 2, 4, sizes=(128, 116, 104, 92, 80, 72, 64))
        draw_lines(draw, lines, fnt, size, MARGIN, H - 250, ink_on(main))
        draw.rectangle((MARGIN, H - 200, MARGIN + 120, H - 188), fill=accent)
        if name:
            draw.text((MARGIN, H - 96), name, font=font("SemiBold", 40), fill=ink_on(main), anchor="ls")
        if profile.get("city"):
            draw.text((W - MARGIN, H - 96), profile["city"][:30], font=font("Medium", 34),
                      fill=ink_on(main), anchor="rs")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=90, optimize=True)
    return out
