"""MCP-side compositor. All pixels come from saved playblasts, never a second Maya call."""

import math
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from . import artifacts

_COLORS = ("#5de4f2", "#ffba47", "#ff709c", "#b2ed69", "#cc9cff", "#ffffff")


def _rectangle(samples, size):
    points = [p for sample in samples for p in sample["bounds"]]
    if not points:
        raise ValueError("No focus bounds visible in front of this camera")
    xs, ys = zip(*points)
    width, height = size
    margin = max(12, 0.1 * max((max(xs) - min(xs)) * width, (max(ys) - min(ys)) * height))
    left = max(0, math.floor(min(xs) * width - margin))
    right = min(width, math.ceil(max(xs) * width + margin))
    top = max(0, math.floor(min(ys) * height - margin))
    bottom = min(height, math.ceil(max(ys) * height + margin))
    if left >= right or top >= bottom:
        raise ValueError("Focus is outside the viewport")
    return left, top, right, bottom


def _trails(image, sample, frame, meta):
    draw = ImageDraw.Draw(image)
    first = meta["times"][0]
    for n, name in enumerate(meta["trails"]):
        color = _COLORS[n]
        plants = meta["plants"].get(name, [])
        path = sample["points"][n]
        last = None
        for i, point in enumerate(path):
            if point is None:
                last = None
                continue
            xy = (point[0] * image.width, point[1] * image.height)
            if last:
                draw.line([last, xy], fill="black", width=4)
                draw.line([last, xy], fill=color, width=2)
            if any(start <= first + i <= end for start, end in plants):
                x, y = xy
                draw.rectangle((x - 5, y - 5, x + 5, y + 5), fill="white", outline="black")
            else:
                draw.circle(xy, radius=3, fill=color, outline="black")
            last = xy
        current = path[int(frame - first)]
        if current:
            xy = (current[0] * image.width, current[1] * image.height)
            draw.circle(xy, radius=6, fill=color, outline="black", width=2)
            if len(meta["trails"]) > 1:
                draw.text((xy[0] + 8, xy[1]), name.rsplit("|", 1)[-1],
                          fill=color, stroke_fill="black", stroke_width=2)


def _jpeg(image):
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=86)
    return stream.getvalue()


def _label(image, label):
    draw = ImageDraw.Draw(image, "RGBA")
    font = ImageFont.load_default(size=15)
    draw.rectangle((0, 0, draw.textlength(label, font=font) + 14, 23), fill=(0, 0, 0, 194))
    draw.text((6, 3), label, font=font, fill="white")


def _join(images, columns):
    width = max(i.width for i in images)
    height = max(i.height for i in images)
    rows = math.ceil(len(images) / columns)
    result = Image.new("RGB", (columns * width, rows * height), "#1b1c20")
    for n, image in enumerate(images):
        x = n % columns * width + (width - image.width) // 2
        y = n // columns * height + (height - image.height) // 2
        result.paste(image, (x, y))
    return result


def _validate_pair(a, b):
    for field in ("scene", "times", "fps", "cameras", "preset", "trails", "plants", "focus"):
        if a[field] != b[field]:
            raise ValueError(f"Comparison requires matching {field}")
    if [s["view"] for s in a["samples"]] != [s["view"] for s in b["samples"]]:
        raise ValueError("Camera position or projection changed between captures")


def _tile(views, index, offset, size, crop, overlay):
    images = []
    for root, meta, samples in views:
        with Image.open(root / f"{index}.jpg") as source:
            if source.size != size:
                raise ValueError("Playblast dimensions changed")
            image = source.convert("RGB")
        _trails(image, samples[offset], meta["times"][offset], meta)
        images.append(image.crop(crop) if crop else image)
    if len(images) == 1:
        return images[0]
    return Image.blend(*images, 0.5) if overlay else _join(images, 2)


def render(folder, compare=None, overlay=False):
    """Use one crop across time and both takes. Never resize individual poses to fit."""
    meta = artifacts.read(folder / "manifest.json")
    takes = [(folder, meta)]
    if compare:
        before = artifacts.directory("job", compare)
        previous = artifacts.read(before / "manifest.json")
        _validate_pair(previous, meta)
        takes.insert(0, (before, previous))

    sheet = meta["mode"] == "contact_sheet"
    times = meta["times"]
    count = len(meta["samples"])
    columns = math.ceil(math.sqrt(count / (2 if compare and not overlay else 1)))
    if len(meta["cameras"]) > 1 and 2 <= len(times) <= 6:
        columns = len(times)
    rows = math.ceil(count / columns)
    with Image.open(folder / "0.jpg") as first:
        size = first.size
    if (meta["focus"] or meta["trails"]) and abs(size[0] - size[1] * meta["aspect"]) > 1:
        raise ValueError("Viewport clamped the aspect ratio. Request smaller dimensions.")

    tiles = []
    for camera_index, camera in enumerate(meta["cameras"]):
        start = camera_index * len(times)
        views = [(root, m, m["samples"][start:start + len(times)]) for root, m in takes]
        crop = None
        if meta["focus"]:
            crop = _rectangle([s for _, _, samples in views for s in samples], size)
        for offset, frame in enumerate(times):
            tile = _tile(views, start + offset, offset, size, crop, overlay)
            if sheet:
                tile.thumbnail((1600 // columns, 1200 // rows), Image.Resampling.LANCZOS)
            if sheet or meta["mode"] == "sequence" or compare:
                name = camera.rsplit("|", 1)[-1] if len(meta["cameras"]) > 1 else ""
                prefix = "A+B" if overlay else "A | B" if compare else ""
                _label(tile, f"{prefix}  f{frame:g}  {name}".strip())
            tiles.append(tile)
    if sheet:
        return [_jpeg(_join(tiles, columns))]
    return [_jpeg(tile) for tile in tiles]
