"""Following a marked thing from photo to photo (for /approach): template matching on small grey pictures.

The template is cut out of the first photo; in each new photo it is searched near where it is expected,
at a few sizes (it grows as the car comes closer), first coarsely on a 160 px wide picture, then finely
at 320 px. The thing may reach out of the picture (close up, a tall thing reaches above it): then only
the part inside is compared, as long as at least half of it is inside. After a good match the template
is renewed from the new photo (the part outside kept from the old template), so it follows the view.
"""
import io

from PIL import Image, ImageChops, ImageOps, ImageStat

FINE_WIDTH = 320
COARSE = 2               # the coarse picture is FINE_WIDTH / COARSE wide
GROW = (0.92, 1.0, 1.1, 1.22, 1.35)   # sizes tried, relative to the last match
SEARCH = 0.25            # search this share of the picture width around the expected place
INSIDE = 0.5             # at least this share of the thing must be inside the picture
LOST_SCORE = 42          # mean grey difference (0..255, contrast-stretched pictures) above which it is lost
UPDATE_SCORE = 30        # renew the template only after a match this good
MIN_TEMPLATE = 6         # px at the coarse size


def grey(jpeg, width=FINE_WIDTH):
    """(small contrast-stretched grey picture, scale from the photo's pixels to it, photo size)."""
    img = Image.open(io.BytesIO(jpeg))
    size = img.size
    img.draft('L', (width, width * 3 // 4))
    small = ImageOps.autocontrast(img.convert('L').resize((width, round(width * size[1] / size[0])),
                                                          Image.Resampling.BOX), cutoff=1)
    return small, width / size[0], size


def _overlap(picture, template, x, y):
    """The part of the template placed at x, y that lies inside the picture: (picture box, template box)."""
    w, h = template.size
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(picture.width, x + w), min(picture.height, y + h)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1), (x0 - x, y0 - y, x1 - x, y1 - y)


def _score(picture, template, x, y):
    inside = _overlap(picture, template, x, y)
    if inside is None:
        return 255.0
    seen, part = inside
    return ImageStat.Stat(ImageChops.difference(picture.crop(seen), template.crop(part))).mean[0]


def _best(picture, template, cx, cy, radius, step):
    """Best (score, x, y) of the template's top-left corner within radius of the centre cx, cy, with at least
    INSIDE of each side length inside the picture."""
    w, h = template.size
    pw, ph = picture.size
    out_x, out_y = int(w * (1 - INSIDE)), int(h * (1 - INSIDE))
    x0, x1 = max(-out_x, int(cx - w / 2 - radius)), min(pw - w + out_x, int(cx - w / 2 + radius))
    y0, y1 = max(-out_y, int(cy - h / 2 - radius)), min(ph - h + out_y, int(cy - h / 2 + radius))
    best = None
    for y in range(y0, y1 + 1, step):
        for x in range(x0, x1 + 1, step):
            s = _score(picture, template, x, y)
            if best is None or s < best[0]:
                best = (s, x, y)
    return best


class Tracker:
    def __init__(self, jpeg, box):
        """box: x1, y1, x2, y2 in the photo's pixels."""
        picture, self.scale, self.size = grey(jpeg)
        x1, y1, x2, y2 = (max(0, min(v, lim)) for v, lim in zip(box, (*self.size, *self.size)))
        if x2 - x1 < 4 or y2 - y1 < 4:
            raise ValueError('box too small or outside the photo')
        self.box = (x1, y1, x2, y2)
        self.template = picture.crop(self._fine(self.box))
        if min(self.template.size) < MIN_TEMPLATE * COARSE:
            raise ValueError(f'box too small: at least {round(MIN_TEMPLATE * COARSE / self.scale)} px wide and high')
        self.score = 0.0

    def _fine(self, box):
        return tuple(round(v * self.scale) for v in box)

    def visible_box(self):
        """The box cut to the picture."""
        x1, y1, x2, y2 = self.box
        w, h = self.size
        return max(0, x1), max(0, y1), min(w, x2), min(h, y2)

    def find(self, jpeg, expect_cx=None):
        """Box of the thing in a new photo (same size as the first; it may reach out of the picture), or None
        if it is lost. expect_cx: where it should be now (pixel column), e.g. the middle after turning to it."""
        picture, scale, size = grey(jpeg)
        if size != self.size:
            raise ValueError(f'photo size changed from {self.size} to {size}')
        coarse = picture.resize((picture.width // COARSE, picture.height // COARSE), Image.Resampling.BOX)
        x1, y1, x2, y2 = self._fine(self.box)
        cx = (expect_cx * scale if expect_cx is not None else (x1 + x2) / 2) / COARSE
        cy = (y1 + y2) / 2 / COARSE
        radius = SEARCH * coarse.width
        tw, th = self.template.size
        candidates = []
        for grow in GROW:
            w, h = round(tw * grow / COARSE), round(th * grow / COARSE)
            if w < MIN_TEMPLATE or h < MIN_TEMPLATE or w > 2 * coarse.width or h > 2 * coarse.height:
                continue
            small = self.template.resize((w, h), Image.Resampling.BOX)
            found = _best(coarse, small, cx, cy, radius, 2)  # every other place, then around the best one
            if found:
                found = _best(coarse, small, found[1] + w / 2, found[2] + h / 2, 1, 1)
                candidates.append((found[0], grow, found[1], found[2]))
        if not candidates:
            return None
        candidates.sort()
        best = None
        for _, grow, x, y in candidates[:2]:  # refine the two best at full size
            w, h = round(tw * grow), round(th * grow)
            fine = self.template.resize((w, h), Image.Resampling.BOX)
            found = _best(picture, fine, x * COARSE + w / 2, y * COARSE + h / 2, COARSE + 1, 1)
            if found and (best is None or found[0] < best[0]):
                best = (found[0], found[1], found[2], fine)
        if best is None:
            return None
        self.score, x, y, fine = best
        if self.score > LOST_SCORE:
            return None
        if self.score < UPDATE_SCORE:  # renew: the part inside from the new picture, the rest from the old template
            seen, part = _overlap(picture, fine, x, y)
            fine.paste(picture.crop(seen), part[:2])
            self.template = fine
        w, h = fine.size
        self.box = tuple(round(v / scale) for v in (x, y, x + w, y + h))
        return self.box
