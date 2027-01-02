"""Reproducible physical modes and logical positions for the monitor fleet runner."""
from dataclasses import dataclass
from random import Random


DEFAULT_SEED = 270102


@dataclass(frozen=True)
class Monitor:
    width: int = 1920
    height: int = 1080
    x: int = 0
    y: int = 0
    scale: float = 1
    rotation: int = 0
    mirror: int | None = None

    def __post_init__(self):
        if any(type(n) is not int for n in (self.width, self.height, self.x, self.y, self.rotation)):
            raise ValueError("mode, position and rotation must be integers")
        if (min(self.width, self.height) < 320 or self.scale not in SCALES
                or self.rotation not in (0, 90, 180, 270)
                or (self.mirror is not None and (type(self.mirror) is not int or self.mirror < 0))):
            raise ValueError("invalid monitor mode, scale, rotation or mirror index")

    @property
    def native(self):
        return (self.height, self.width) if self.rotation in (90, 270) else (self.width, self.height)

    @property
    def rect(self):
        width, height = self.native
        return self.x, self.y, round(width / self.scale), round(height / self.scale)


SCALES = (1, 1.25, 1.5, 1.75, 2)


FIXED = {
    "one-monitor": (Monitor(),),
    "laptop-under-external": (Monitor(1920, 1080, 320, 1440), Monitor(2560, 1440)),
    "portrait-on-left": (Monitor(), Monitor(x=-1080, y=-320, rotation=90)),
    "4k-and-1080p": (Monitor(3840, 2160, scale=1.5), Monitor(x=2560, y=360)),
    "shifted-middle": (Monitor(), Monitor(x=1920, y=-240), Monitor(x=3840)),
    "small-over-ultrawide": (Monitor(3440, 1440), Monitor(1024, 768, 1208, -768)),
    "three-in-l": (Monitor(), Monitor(x=1920), Monitor(x=1920, y=1080)),
    "different-scales-stacked": (Monitor(scale=1.25), Monitor(2560, 1440, -256, 864, 2)),
    "two-scaled-portraits": (Monitor(1680, 1050, scale=1.75, rotation=270),
                             Monitor(1920, 1080, 600, 60, 1.5, 90)),
    "mirrored-projector": (Monitor(), Monitor(mirror=0)),
    "three-in-t": (Monitor(), Monitor(x=1920), Monitor(x=960, y=1080)),
}

MODES = ((1024, 768), (1280, 720), (1680, 1050), (1920, 1080), (2560, 1440),
         (3440, 1440), (5120, 1440), (3840, 2160))


def random_layout(seed, index, max_monitors=5, scales=SCALES, rotations=(0, 90, 180, 270),
                  allow_gaps=True, allow_mirror=True, modes=MODES, head_modes=None, allow_corners=True):
    # Each index is independently replayable, even if other layouts were skipped.
    rng = Random(f"{seed}/{index}")
    count = rng.randint(1, max_monitors)
    shape = rng.choice(("row", "stack", "staircase", "corners", "gaps"))
    if (shape == "gaps" and not allow_gaps) or (shape == "corners" and not allow_corners):
        shape = "row"
    available = [(w, h, scale) for w, h in modes for scale in scales
                 if (w / scale).is_integer() and (h / scale).is_integer()]
    placed = []
    x = y = 0
    for number in range(count):
        w, h, scale = rng.choice(head_modes[number] if head_modes is not None else available)
        rotation = rng.choice(rotations)
        if number == count - 1 and number and allow_mirror and rng.randrange(8) == 0:
            placed.append(Monitor(placed[0].width, placed[0].height, mirror=0))
            break
        monitor = Monitor(w, h, x, y, scale, rotation)
        placed.append(monitor)
        _, _, width, height = monitor.rect
        if shape == "stack":
            x += rng.randint(-width // 4, width // 4)
            y += height
        else:
            x += width
            if shape == "gaps":
                x += rng.randint(20, 120)
            if shape == "corners":
                y += height
            if shape == "staircase":
                y += height // 3
    anchor = rng.choice(placed)
    return tuple(Monitor(m.width, m.height, m.x - anchor.x, m.y - anchor.y,
                         m.scale, m.rotation, m.mirror) for m in placed)


def region_cases(rects):
    """Half-open logical rectangles, with both drag endpoints on visible outputs."""
    for i, (x, y, w, h) in enumerate(rects):
        for name, a, b in (("tl", x + 8, y + 8), ("tr", x + w - 88, y + 8),
                           ("bl", x + 8, y + h - 88), ("br", x + w - 88, y + h - 88),
                           ("inside", x + w // 2 - 40, y + h // 2 - 40)):
            yield f"head-{i + 1}-{name}", (a, b, a + 80, b + 80)
    for i, (x, y, w, h) in enumerate(rects):
        for j, (u, v, p, q) in enumerate(rects[i + 1:], i + 1):
            overlap_y = min(y + h, v + q) - max(y, v)
            overlap_x = min(x + w, u + p) - max(x, u)
            if overlap_y >= 32:
                a, b = (x + w, u) if x < u else (u + p, x)
                if a <= b:
                    top = max(y, v) + (overlap_y - 32) // 2
                    yield f"heads-{i + 1}-{j + 1}-{'border' if a == b else 'gap'}", (a - 32, top, b + 32, top + 32)
            elif overlap_x >= 32:
                a, b = (y + h, v) if y < v else (v + q, y)
                if a <= b:
                    left = max(x, u) + (overlap_x - 32) // 2
                    yield f"heads-{i + 1}-{j + 1}-{'border' if a == b else 'gap'}", (left, a - 32, left + 32, b + 32)
            else:
                left, right = sorted(((x, y, w, h), (u, v, p, q)))
                if left[1] < right[1] and left[0] + left[2] <= right[0] and left[1] + left[3] <= right[1]:
                    yield f"heads-{i + 1}-{j + 1}-diagonal", (left[0] + left[2] - 32,
                            left[1] + left[3] - 32, right[0] + 32, right[1] + 32)
