"""Make the picture a shared link to the Scholarship Passport Index shows: the map from the built page, 1200 x 630.

    python build.py && python tools/passport_card.py

Run it after the ranking's colours move noticeably. It needs Chrome and Pillow, and writes
src/assets/share-passport-index.jpg.
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAGE = ROOT / "_site" / "scholarship-passport-index" / "index.html"
CHROME = next((c for c in (shutil.which("chrome"), shutil.which("google-chrome"),
                           r"C:\Program Files\Google\Chrome\Application\chrome.exe") if c and pathlib.Path(c).exists()), None)
STEPS = {"1": .13, "2": .3, "3": .5, "4": .76, "5": 1}


def main():
    if not CHROME:
        sys.exit("Chrome is needed to draw the card.")
    html = PAGE.read_text(encoding="utf-8")
    edition = json.loads((ROOT / "data" / "passports.json").read_text(encoding="utf-8"))["edition"]
    tiles = "".join(f'<i style="grid-area:{area};--o:{STEPS[s]}" class="{"on" if s in "45" else ""}"><b>{code}</b></i>' for s, area, code in
                    re.findall(r'<a class="spi-tile s(\d)" style="grid-area:([\d/]+)"[^>]*><span>([A-Z]{2})</span>', html))
    logo = re.search(r'<svg class="brand-logo".*?</svg>', html, re.S).group(0)
    card = f"""<!DOCTYPE html><meta charset="utf-8"><style>
*{{margin:0;box-sizing:border-box}}
body{{width:1200px;height:630px;background:#0C1730;color:#F6F1E6;font-family:Georgia,serif;position:relative;overflow:hidden}}
h1{{position:absolute;left:0;right:0;top:24px;text-align:center;font-weight:400;font-size:46px;line-height:1.08;letter-spacing:-.01em}}
.g{{position:absolute;left:104px;width:992px;top:86px;display:grid;grid-template-columns:repeat(32,1fr);gap:3px}}
.g i{{position:relative;aspect-ratio:1;border-radius:5px;background:#16233F;overflow:hidden;display:grid;place-items:center;
font:600 11px "Segoe UI",Arial,sans-serif;color:#F6F1E6}}
.g i::before{{content:"";position:absolute;inset:0;background:#E3B352;opacity:var(--o)}}
.g i.on{{color:#0C1730}} .g b{{position:relative;font-weight:600}}
p{{position:absolute;right:48px;bottom:40px;text-align:right;font:600 24px/1.25 "Segoe UI",Arial,sans-serif;color:#E3B352}}
.brand-logo{{position:absolute;left:48px;bottom:36px;height:66px;width:auto;color:#F6F1E6}}
</style><h1>Which passport opens the most scholarships?</h1>{logo}<div class="g">{tiles}</div><p>Scholarship<br>Passport Index {edition}</p>"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "card.html").write_text(card, encoding="utf-8")
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={tmp / 'profile'}",
                        "--force-device-scale-factor=2", "--window-size=1200,630", f"--screenshot={tmp / 'card.png'}",
                        (tmp / "card.html").as_uri()], check=True, timeout=60, capture_output=True)
        out = ROOT / "src" / "assets" / "share-passport-index.jpg"
        Image.open(tmp / "card.png").convert("RGB").resize((1200, 630), Image.LANCZOS).save(out, "JPEG", quality=88, optimize=True, progressive=True)
    print(f"{out.name}  {out.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
