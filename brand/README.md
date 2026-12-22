# Deload brand

Three weight plates on a bar, each lighter than the last, as the load comes off.

| File | Use |
| --- | --- |
| `banner-dark.png` | Top of the README, in both GitHub themes |
| `banner-light.png` | Anywhere that has to be white |
| `social.png` | GitHub's social preview, 1280 × 640 |
| `icon.png` | App icon and avatar |
| `menu.png` | The sample menu in the README, drawn from `menu.html` with made-up names |
| `mark.svg` | 32 pixels and smaller |

- **Color:** black, white, and the grays between. The only color is the status dot in the menu: 🟢 🟡 🔴.
- **Type:** set by hand, so the images carry none.
- **Space:** one object with plenty of empty space around it.
- **Voice:** short and plain. "Take the load off your Mac."

The x-ray look is inspired by [Eli Rousso](https://x.com/elirousso). [render.py](render.py) draws the images. Edit it to change them.

To redraw the sample menu, edit `menu.html` and run this from the repo folder:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --user-data-dir=/tmp/deload-menu --force-device-scale-factor=3 --default-background-color=00000000 --window-size=716,716 --screenshot="$PWD/brand/menu.png" "file://$PWD/brand/menu.html"
```
