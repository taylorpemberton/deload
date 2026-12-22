"""Draws the Deload brand images: three weight plates on a bar, each lighter than the last, as an x-ray.

Needs numpy and Pillow. Run: python3 brand/render.py"""

import os

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
# Position along the bar, radius, half thickness, brightness.
PLATES = [(-1.00, 1.00, 0.13, 1.00), (0.06, 0.74, 0.10, 0.66), (0.92, 0.50, 0.075, 0.40)]
HOLE, ROUND, BAR = 0.12, 0.05, (0.045, 1.75, 0.5)
YAW, PITCH = np.radians(-57), np.radians(14)


def plate(x, r, radius, half):
    """Distance to a disc with a hole. The face is thinner between the hub and the rim."""
    middle, width = (radius + HOLE) / 2, (radius - HOLE) / 2
    dish = 0.5 * half / (1 + (np.abs(r - middle) / (width * 0.62)) ** 10)
    dx, dr = np.abs(x) - (half - dish) + ROUND, np.abs(r - middle) - width + ROUND
    return np.hypot(np.maximum(dx, 0), np.maximum(dr, 0)) + np.minimum(np.maximum(dx, dr), 0) - ROUND


def render(width, height, scale, steps=620):
    """Adds up the surfaces each ray crosses. Edges glow and faces stay clear, like an x-ray."""
    u = (np.arange(width, dtype=np.float32) + 0.5 - width / 2) / height / scale - 0.10
    v = -(np.arange(height, dtype=np.float32) + 0.5 - height / 2) / height / scale
    u, v = np.meshgrid(u, v)
    cy, sy, cp, sp = np.cos(YAW), np.sin(YAW), np.cos(PITCH), np.sin(PITCH)
    light, depth = np.zeros_like(u), np.linspace(-2.1, 2.1, steps, dtype=np.float32)
    step = depth[1] - depth[0]
    for t in depth:
        y, z = v * cp - t * sp, v * sp + t * cp
        x, z = u * cy + z * sy, -u * sy + z * cy
        r = np.hypot(y, z)
        for at, radius, half, bright in PLATES:
            d = plate(x - at, r, radius, half)
            light += bright * step * (np.exp(-((d / 0.0085) ** 2)) * 4.2 + np.where(d < 0, 0.10, 0))
        radius, end, bright = BAR
        d = np.maximum(r - radius, np.abs(x) - end)
        light += bright * step * np.exp(-((d / 0.0085) ** 2)) * 4.2
    return 1 - np.exp(-1.35 * np.maximum(light - 0.03, 0))


def center(light):
    """Moves the plates to the middle by their outline."""
    ys, xs = np.where(light > 0.02)
    move = [round((size - 1 - at.min() - at.max()) / 2) for size, at in zip(light.shape, (ys, xs))]
    return np.roll(light, move, axis=(0, 1))


def film(light, paper):
    """White on black, or the same film as a negative."""
    value = np.clip(light, 0, 1) if paper == "dark" else 1 - np.clip(light * 0.92, 0, 1)
    noise = np.random.default_rng(1).uniform(-0.5, 0.5, value.shape)  # Stops bands in the soft grays.
    noise[(value <= 0) | (value >= 1)] = 0
    return Image.fromarray(np.clip(value * 255 + noise, 0, 255).round().astype("uint8"))


def rounded(image, radius):
    """Clear corners. GitHub drops CSS, so the rounding has to be in the file."""
    mask = Image.new("L", (image.width * 4, image.height * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * 4, fill=255)
    image = image.convert("LA")
    image.putalpha(mask.resize(image.size, Image.LANCZOS))
    return image


def main():
    art = center(render(1600, 1000, 0.34))
    for paper, back in (("dark", 0), ("light", 255)):
        banner = Image.new("L", (2560, 1280), back)
        banner.paste(film(art, paper), (480, 140))
        # 24 pixels at the 838 that GitHub shows a README image.
        rounded(banner, 73).save(f"{HERE}/banner-{paper}.png", optimize=True)
        if paper == "dark":
            banner.resize((1280, 640), Image.LANCZOS).save(f"{HERE}/social.png", optimize=True)
    square = np.pad(art, ((50, 50), (0, 0)))[:, 250:1350]
    icon = film(square, "dark").resize((1024, 1024), Image.LANCZOS).convert("RGBA")
    mask = Image.new("L", (4096, 4096), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 4095, 4095), 920, fill=255)
    icon.putalpha(mask.resize((1024, 1024), Image.LANCZOS))
    icon.save(f"{HERE}/icon.png", optimize=True)


if __name__ == "__main__":
    main()
