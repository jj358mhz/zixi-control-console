"""Write the console's brand files into app/static/brand/ (and favicon.svg).

One mark everywhere: the blue→teal tile with a white Z. The header, the
browser tab and Authentik's sign-in all use these files.

    uv run --with pillow python scripts/make_brand.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
BRAND = STATIC / "brand"

BLUE = (0x2F, 0x8C, 0xFF)
TEAL = (0x14, 0xB8, 0xA6)
BG = "#0a0a0b"
NAME = "Zixi Control Console"

# The Z on a 32-unit tile: top bar, diagonal, bottom bar.
Z_POINTS = [(9, 10), (23, 10), (9, 22), (23, 22)]
Z_WIDTH = 3
RADIUS = 7

GRAD = (
    '<linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#2f8cff"/><stop offset="1" stop-color="#14b8a6"/>'
    "</linearGradient>"
)
Z_PATH = "M9 10h14l-14 12h14"


def tile(x: float = 0, y: float = 0, size: float = 32) -> str:
    s = size / 32
    return (
        f'<g transform="translate({x} {y}) scale({s:g})">'
        f'<rect width="32" height="32" rx="{RADIUS}" fill="url(#g)"/>'
        f'<path d="{Z_PATH}" fill="none" stroke="#fff" stroke-width="{Z_WIDTH}" '
        'stroke-linecap="round" stroke-linejoin="round"/></g>'
    )


def mark_svg() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        f"<defs>{GRAD}</defs>{tile()}</svg>\n"
    )


def wordmark_svg(text_color: str) -> str:
    # Shown as an <img> (Authentik), so web fonts don't load: textLength
    # keeps the width the same whatever sans-serif the viewer has.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 560 64">'
        f"<defs>{GRAD}</defs>{tile(0, 0, 64)}"
        f'<text x="82" y="45" fill="{text_color}" font-size="38" font-weight="700" '
        "font-family=\"'Space Grotesk', 'Helvetica Neue', Arial, sans-serif\" "
        f'textLength="474" lengthAdjust="spacingAndGlyphs">{NAME}</text></svg>\n'
    )


def background_svg() -> str:
    # Authentik's flow background: the console's near-black with soft glows
    # in the two brand colours.
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1920 1080" '
        'preserveAspectRatio="xMidYMid slice"><defs>'
        '<radialGradient id="a" cx="0.15" cy="0.1" r="0.7">'
        '<stop offset="0" stop-color="#2f8cff" stop-opacity="0.35"/>'
        '<stop offset="1" stop-color="#2f8cff" stop-opacity="0"/></radialGradient>'
        '<radialGradient id="b" cx="0.9" cy="0.95" r="0.7">'
        '<stop offset="0" stop-color="#14b8a6" stop-opacity="0.3"/>'
        '<stop offset="1" stop-color="#14b8a6" stop-opacity="0"/></radialGradient>'
        f'</defs><rect width="1920" height="1080" fill="{BG}"/>'
        '<rect width="1920" height="1080" fill="url(#a)"/>'
        '<rect width="1920" height="1080" fill="url(#b)"/></svg>\n'
    )


def mark_png(size: int, *, rounded: bool = True) -> Image.Image:
    """The mark as a PNG, drawn 4x large and scaled down for smooth edges."""
    big = size * 4
    u = big / 32
    grad = Image.new("RGB", (big, big))
    px = grad.load()
    for yy in range(big):
        for xx in range(big):
            t = (xx + yy) / (2 * (big - 1))
            px[xx, yy] = tuple(round(a + (b - a) * t) for a, b in zip(BLUE, TEAL, strict=True))
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    mask = Image.new("L", (big, big), 0)
    if rounded:
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), RADIUS * u, fill=255)
    else:
        mask.paste(255, (0, 0, big, big))
    img.paste(grad, (0, 0), mask)
    draw = ImageDraw.Draw(img)
    pts = [(x * u, y * u) for x, y in Z_POINTS]
    w = Z_WIDTH * u
    draw.line(pts, fill="white", width=round(w), joint="curve")
    for x, y in pts:  # round caps and joins
        draw.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill="white")
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    BRAND.mkdir(parents=True, exist_ok=True)
    (STATIC / "favicon.svg").write_text(mark_svg())
    (BRAND / "mark.svg").write_text(mark_svg())
    (BRAND / "wordmark.svg").write_text(wordmark_svg("#f4f4f5"))
    (BRAND / "wordmark-dark.svg").write_text(wordmark_svg("#0a0a0b"))
    (BRAND / "background.svg").write_text(background_svg())
    mark_png(32).save(BRAND / "favicon-32.png")
    mark_png(512).save(BRAND / "icon-512.png")
    # iOS rounds the corners itself and wants no transparency.
    mark_png(180, rounded=False).convert("RGB").save(STATIC / "apple-touch-icon.png")
    print("wrote", ", ".join(sorted(p.name for p in BRAND.iterdir())))


if __name__ == "__main__":
    main()
