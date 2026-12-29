#!/usr/bin/env python3
"""Make a YouTube thumbnail (1280x720 JPEG) from one frame of a recording.

The frame is brightened, its own code panel is enlarged along the top, and the
title is set large enough to read at phone size.

Usage (needs Pillow and ffmpeg; the font must allow this use, e.g. Hack Bold):
  python3 ops/recorded-loop/make_thumbnail.py rec.mp4 3830 1 out.jpg --font HackNerdFontMono-Bold.ttf
"""
import argparse
import io
import subprocess

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont

W, H = 1280, 720
CODE_PANEL = (184, 22, 716, 128)  # where the 720p recording shows its code


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("recording")
    ap.add_argument("second", type=float, help="which frame to use")
    ap.add_argument("number", type=int, help="mix number")
    ap.add_argument("output")
    ap.add_argument("--font", required=True)
    ap.add_argument("--minutes", type=int, default=90)
    a = ap.parse_args()

    png = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(a.second), "-i", a.recording,
         "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
        check=True, capture_output=True).stdout
    frame = Image.open(io.BytesIO(png)).convert("RGB").resize((W, H))

    # Visuals: the area below the code panel, filling the picture.
    art = frame.crop((160, 145, 1120, 685)).resize((W, H), Image.LANCZOS)
    art = ImageEnhance.Color(art.filter(ImageFilter.GaussianBlur(1))).enhance(1.4)
    art = art.point(lambda v: min(255, int(255 * (v / 255) ** 0.62 * 1.25)))
    # Code: enlarged from the same frame.
    code = frame.crop(CODE_PANEL).resize((W, 255), Image.LANCZOS).convert("L")
    code = code.point(lambda v: max(0, min(255, int((v - 60) * 2.2))))
    art.paste(Image.blend(art.crop((0, 0, W, 255)), Image.new("RGB", (W, 255)), 0.6), (0, 0))
    layer = Image.new("RGB", (W, H))
    layer.paste(Image.merge("RGB", (code, code, code)), (0, 0))
    art = ImageChops.screen(art, layer)

    lines = [("LIVE CODING", 178, 228), (f"TECHNO MIX #{a.number}", 150 if a.number < 10 else 138, 398)]
    small = ImageFont.truetype(a.font, 84)
    shade = Image.new("L", (W, H))
    text = Image.new("RGBA", (W, H))
    for draw, grow in ((ImageDraw.Draw(shade), 14), (ImageDraw.Draw(text), 0)):
        for line, size, y in lines:
            fill = 255 if grow else "white"
            draw.text((48, y), line, font=ImageFont.truetype(a.font, size), fill=fill, stroke_width=grow)
        draw.text((52, 588), "NICTIA", font=small, fill=255 if grow else "white", stroke_width=grow)
        draw.rounded_rectangle((420, 588, 730, 692), 14, fill=255 if grow else "white")
        if not grow:
            draw.text((575, 640), f"{a.minutes} MIN", font=ImageFont.truetype(a.font, 78), fill="black", anchor="mm")
    shade = shade.filter(ImageFilter.GaussianBlur(16)).point(lambda v: int(v * 0.85))
    art.paste("black", mask=shade)
    art.paste(text, mask=text)
    art.save(a.output, quality=92)


if __name__ == "__main__":
    main()
