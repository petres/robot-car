"""Scales drawn onto photos for agents (grid=1): the angle from straight ahead along the top edge,
pixel positions along the bottom and left edges (for boxes), a dashed centre line, and the floor in
perspective: the horizon, the car's track (where its sides pass) and floor distances in cm on the right.
Angles count from the car's heading: with a camera turned a little (yaw), straight ahead is off the photo's middle.
Also boxes (approach targets).
An agent reads "the door is at +12°" off the scale instead of working it out from pixels."""
import io
import math

from PIL import Image, ImageDraw, ImageFont

COLOUR = (255, 230, 0)
SHADOW = (0, 0, 0)
TRACK_COLOUR = (0, 210, 255)
TRACK_FAR_CM = 300         # the track lines end this far ahead
FLOOR_MARKS_CM = (10, 15, 20, 30, 50, 100)  # floor distances marked (beyond 1 m the rows crowd at the horizon)
LABEL_ORDER_CM = (10, 20, 50, 100, 30, 15)
OUTLINE_CM = (20, 50, 100)  # the car's cross-section drawn at these distances (with the car's height)
OUTLINE_COLOUR = (255, 120, 220)  # labelled in this order, each only with a label height of room


def focal(width, fov_deg):
    """Focal length in pixels for a photo `width` pixels wide and a horizontal field of view."""
    return width / 2 / math.tan(math.radians(fov_deg / 2))


def column_at(deg, width, fov_deg, yaw_deg=0.0):
    """Pixel column of a direction `deg` degrees right of the car's heading (straight ahead); yaw_deg: how far
    the camera points right of the heading."""
    return width / 2 + focal(width, fov_deg) * math.tan(math.radians(deg - yaw_deg))


def degrees_at(x, width, fov_deg, yaw_deg=0.0):
    """Direction of pixel column x: degrees right of the car's heading (negative: left)."""
    return math.degrees(math.atan((x - width / 2) / focal(width, fov_deg))) + yaw_deg


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):  # Pillow without FreeType: the small bitmap font
        return ImageFont.load_default()


def floor_view(width, height, fov_deg, floor, far_cm=TRACK_FAR_CM):
    """The floor in perspective, for a photo: (horizon row, track lines [(x_near, y_near, x_far, y_far)] for the
    car's left and right side, distance marks [(d_cm, row, x_left, x_right)], car outlines [(d_cm, top row)]:
    the top of the car's cross-section standing d cm ahead, with car_height in floor). floor: dict with left, right
    (the car's sides in cm, relative to the camera, left negative), camera_height (cm) and horizon (the row of
    the horizon as a share of the photo height; 0.5 for a level camera). A pinhole camera: the floor point d cm
    ahead and X cm to the side is at column w/2 + F X / d, row horizon + F H / d (yaw: the camera points that
    many degrees right of the heading, which shifts the columns)."""
    f = focal(width, fov_deg)
    cam_h = floor['camera_height']
    yaw = floor.get('yaw', 0.0)
    horizon = floor.get('horizon', 0.5) * height
    near = cam_h * f / (height - horizon)  # the floor's nearest visible point (bottom row)

    def column(side, d):
        return column_at(math.degrees(math.atan2(side, d)), width, fov_deg, yaw)

    lines = []
    for side in (floor['left'], floor['right']):
        d0 = near
        x0 = column(side, d0)
        if not 0 <= x0 <= width:  # enters the picture through its side edge, farther away
            edge = 0 if x0 < 0 else width
            slope = math.tan(math.radians(degrees_at(edge, width, fov_deg, yaw)))
            d0 = side / slope if slope and side / slope > near else near
            x0 = edge
        lines.append((x0, horizon + f * cam_h / d0, column(side, far_cm), horizon + f * cam_h / far_cm))
    marks = [(d, horizon + f * cam_h / d, column(floor['left'], d), column(floor['right'], d))
             for d in FLOOR_MARKS_CM if d > near]
    outlines = []
    if floor.get('car_height'):  # the car's cross-section (width x height) standing at these distances
        outlines = [(d, horizon - f * (floor['car_height'] - cam_h) / d) for d in OUTLINE_CM if d > near]
    return horizon, lines, marks, outlines


def annotate(jpeg, fov_deg, grid=True, box=None, floor=None, quality=88, yaw_deg=0.0):
    """The JPEG with the scales (grid) and/or a box (x1, y1, x2, y2 in its pixels) drawn on it; with the scales
    the floor in perspective if given (see floor_view): horizon, the car's track, distances in cm."""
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
        for deg in range(int(yaw_deg - half) // 5 * 5 - 5, int(yaw_deg + half) + 6, 5):
            x = column_at(deg, w, fov_deg, yaw_deg)
            if not 0 <= x < w:
                continue
            major = deg % 10 == 0
            d.line([(x, 0), (x, size * (0.9 if major else 0.45))], fill=COLOUR + (255,), width=line)
            if major and abs(x - w / 2) < w / 2 - size:
                label((x, size), f'{deg:+d}°' if deg else '0°', 'mt')
        ahead = column_at(0, w, fov_deg, yaw_deg)  # straight ahead (the heading), dashed below the degree labels
        for y in range(int(size * 2.3), h - size, size):
            d.line([(ahead, y), (ahead, y + size * 0.5)], fill=COLOUR + (120,), width=line)
        step = 100 if w <= 1000 else 200
        for x in range(step, w, step):
            d.line([(x, h), (x, h - size * 0.5)], fill=COLOUR + (200,), width=line)
            label((x, h - size * 0.6), str(x), 'mb')
        for y in range(step, h, step):
            d.line([(0, y), (size * 0.5, y)], fill=COLOUR + (200,), width=line)
            label((size * 0.6, y), str(y), 'lm')
    if grid and floor is not None:
        horizon, lines, marks, outlines = floor_view(w, h, fov_deg, floor)
        for x in range(0, w, size):  # the horizon, dashed: the camera's eye level
            d.line([(x, horizon), (x + size * 0.4, horizon)], fill=TRACK_COLOUR + (110,), width=line)
        for x0, y0, x1, y1 in lines:
            d.line([(x0, y0), (x1, y1)], fill=TRACK_COLOUR + (190,), width=line + 1)
        tops = dict(outlines)
        for dist, y, xl, xr in marks:  # the car's outline: what would hit it there
            if dist in tops:
                top = tops[dist]
                d.line([(xl, y), (xl, top), (xr, top), (xr, y)], fill=OUTLINE_COLOUR + (150,), width=line)
        rows = {}
        for dist, y, xl, xr in marks:
            d.line([(max(0, xl), y), (min(w - 1, xr), y)], fill=TRACK_COLOUR + (110,), width=line)
            d.line([(w - size * 0.5, y), (w, y)], fill=TRACK_COLOUR + (255,), width=line)
            rows[dist] = y
        labelled = []
        for dist in LABEL_ORDER_CM:
            y = rows.get(dist)
            if y is None or y > h - size * 1.4 or any(abs(y - other) < size for other in labelled):
                continue  # not in the picture, under the pixel labels, or no room
            labelled.append(y)
            d.text((w - size * 0.6, y), f'{dist} cm', font=font, fill=TRACK_COLOUR + (255,), anchor='rm',
                   stroke_width=max(1, size // 6), stroke_fill=SHADOW + (200,))
    if box is not None:
        x1, y1, x2, y2 = box
        d.rectangle([x1, y1, x2, y2], outline=(0, 255, 120, 255), width=max(2, w // 300))
    out = io.BytesIO()
    Image.alpha_composite(img, layer).convert('RGB').save(out, 'JPEG', quality=quality)
    return out.getvalue()
