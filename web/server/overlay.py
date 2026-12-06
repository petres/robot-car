"""Scales drawn onto photos for agents (grid=1): the angle from straight ahead along the top edge,
pixel positions along the bottom and left edges, and a dashed centre line. Also boxes (approach targets).
An agent reads "the door is at +12°" off the scale instead of working it out from pixels."""
import io
import math

from PIL import Image, ImageDraw, ImageFont

COLOUR = (255, 230, 0)
SHADOW = (0, 0, 0)


def focal(width, fov_deg):
    """Focal length in pixels for a photo `width` pixels wide and a horizontal field of view."""
    return width / 2 / math.tan(math.radians(fov_deg / 2))


def column_at(deg, width, fov_deg):
    """Pixel column of a direction `deg` degrees right of straight ahead."""
    return width / 2 + focal(width, fov_deg) * math.tan(math.radians(deg))


def degrees_at(x, width, fov_deg):
    """Direction of pixel column x: degrees right of straight ahead (negative: left)."""
    return math.degrees(math.atan((x - width / 2) / focal(width, fov_deg)))


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):  # Pillow without FreeType: the small bitmap font
        return ImageFont.load_default()


def annotate(jpeg, fov_deg, grid=True, box=None, quality=88):
    """The JPEG with the scales (grid) and/or a box (x1, y1, x2, y2 in its pixels) drawn on it."""
    img = Image.open(io.BytesIO(jpeg)).convert('RGBA')
    w, h = img.size
    layer = Image.new('RGBA', img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    size = max(11, w // 45)
    font = _font(size)
    line = max(1, w // 400)

    def label(xy, text, anchor):
        d.text(xy, text, font=font, fill=COLOUR + (255,), anchor=anchor, stroke_width=max(1, size // 6),
               stroke_fill=SHADOW + (200,))

    if grid:
        half = fov_deg / 2
        for deg in range(-int(half) // 5 * 5, int(half) + 1, 5):
            x = column_at(deg, w, fov_deg)
            if not 0 <= x < w:
                continue
            major = deg % 10 == 0
            d.line([(x, 0), (x, size * (0.9 if major else 0.45))], fill=COLOUR + (255,), width=line)
            if major and abs(x - w / 2) < w / 2 - size:
                label((x, size), f'{deg:+d}°' if deg else '0°', 'mt')
        for y in range(int(size * 2.3), h - size, size):  # dashed centre line, below the degree labels
            d.line([(w / 2, y), (w / 2, y + size * 0.5)], fill=COLOUR + (120,), width=line)
        step = 100 if w <= 1000 else 200
        for x in range(step, w, step):
            d.line([(x, h), (x, h - size * 0.5)], fill=COLOUR + (200,), width=line)
            label((x, h - size * 0.6), str(x), 'mb')
        for y in range(step, h, step):
            d.line([(0, y), (size * 0.5, y)], fill=COLOUR + (200,), width=line)
            label((size * 0.6, y), str(y), 'lm')
    if box is not None:
        x1, y1, x2, y2 = box
        d.rectangle([x1, y1, x2, y2], outline=(0, 255, 120, 255), width=max(2, w // 300))
    out = io.BytesIO()
    Image.alpha_composite(img, layer).convert('RGB').save(out, 'JPEG', quality=quality)
    return out.getvalue()
