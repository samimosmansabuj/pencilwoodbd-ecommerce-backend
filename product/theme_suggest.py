import colorsys

from PIL import Image

SAMPLE_SIZE = 96
STORE_ACCENT = (23, 179, 163)
MERGE_DISTANCE = 52


def _hex(rgb):
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(v)))) for v in rgb)


def _to_hsv(rgb):
    return colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)


def _from_hsv(h, s, v):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (r * 255, g * 255, b * 255)


def _luminance(rgb):
    def channel(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])


def _hue_gap(a, b):
    d = abs(a - b) % 1.0
    return min(d, 1.0 - d)


def _opaque_pixels(image):
    rgba = image.convert("RGBA")
    rgba.thumbnail((SAMPLE_SIZE, SAMPLE_SIZE))
    return [(r, g, b) for r, g, b, a in rgba.getdata() if a >= 128]


def _clusters(pixels):
    buckets = {}
    for r, g, b in pixels:
        key = (r >> 4, g >> 4, b >> 4)
        entry = buckets.setdefault(key, [0, 0, 0, 0])
        entry[0] += 1
        entry[1] += r
        entry[2] += g
        entry[3] += b
    merged = []
    for count, r, g, b in sorted(buckets.values(), key=lambda e: -e[0]):
        centre = (r / count, g / count, b / count)
        for cluster in merged:
            c = cluster["rgb"]
            if sum((c[i] - centre[i]) ** 2 for i in range(3)) ** 0.5 < MERGE_DISTANCE:
                total = cluster["count"] + count
                cluster["rgb"] = tuple((c[i] * cluster["count"] + centre[i] * count) / total for i in range(3))
                cluster["count"] = total
                break
        else:
            merged.append({"rgb": centre, "count": count})
    total = float(len(pixels))
    for cluster in merged:
        cluster["share"] = cluster["count"] / total
        cluster["hsv"] = _to_hsv(cluster["rgb"])
    merged.sort(key=lambda c: -c["count"])
    return merged


def _vibrancy(cluster):
    h, s, v = cluster["hsv"]
    return (cluster["share"] ** 0.5) * s * (0.5 + 0.5 * v)


def suggest_theme(file_obj):
    image = Image.open(file_obj)
    image.load()
    pixels = _opaque_pixels(image)
    if not pixels:
        raise ValueError("empty image")
    clusters = _clusters(pixels)
    mean_luminance = sum(_luminance(c["rgb"]) * c["share"] for c in clusters)
    light_page = mean_luminance > 0.55

    vibrant = [c for c in clusters if c["hsv"][1] >= 0.35 and 0.3 <= c["hsv"][2] <= 0.98]
    vibrant.sort(key=_vibrancy, reverse=True)

    if vibrant:
        main = vibrant[0]["rgb"]
    else:
        main = STORE_ACCENT
    main_h, main_s, main_v = _to_hsv(main)

    bottom = None
    for cluster in vibrant[1:]:
        if _hue_gap(cluster["hsv"][0], main_h) >= 0.06:
            bottom = _from_hsv(cluster["hsv"][0], cluster["hsv"][1], max(cluster["hsv"][2], 0.85))
            break
    if bottom is None:
        bottom = _from_hsv(main_h + 0.1, max(main_s * 0.85, 0.55), max(main_v, 0.9))

    bottom_h, bottom_s, bottom_v = _to_hsv(bottom)
    highlight = None
    for cluster in vibrant[1:]:
        h = cluster["hsv"][0]
        if _hue_gap(h, main_h) >= 0.06 and _hue_gap(h, bottom_h) >= 0.06:
            highlight = _from_hsv(h, cluster["hsv"][1], max(cluster["hsv"][2], 0.85))
            break
    if highlight is None:
        highlight = _from_hsv(bottom_h, bottom_s * 0.65, 1.0)

    if light_page:
        light = [c for c in clusters if c["hsv"][2] >= 0.8 and c["hsv"][1] < 0.25]
        base = max(light, key=lambda c: c["share"]) if light else None
        hue = base["hsv"][0] if base is not None and base["hsv"][1] >= 0.06 else main_h
        background = _from_hsv(hue, 0.05, 0.97)
    else:
        tint = main_s if main_s < 0.15 else max(0.5, min(0.95, main_s))
        background = _from_hsv(main_h, tint, 0.16)

    return {
        "primary": _hex(main),
        "secondary": _hex(bottom),
        "highlight": _hex(highlight),
        "background": _hex(background),
        "light": light_page,
        "swatches": [_hex(c["rgb"]) for c in clusters[:6]],
    }
