"""Download portable open-source fonts into fonts/.

Subtitle presets that reference a *bundled* font render identically on Windows,
macOS and the Linux VPS. Presets that reference a system font (Impact on
Windows, Helvetica on macOS) break the moment the project moves. Run this once
per machine — or during a Docker build — so the portable set is available:

    python scripts/fetch_fonts.py

All fonts here are SIL Open Font License 1.1 (redistributable, embeddable).
Only the standard library is used, so this works before any pip install.
"""
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = PROJECT_ROOT / "fonts"

GOOGLE_FONTS_RAW = "https://raw.githubusercontent.com/google/fonts/main"

# Only static .ttf instances — Google's repo serves several families as variable
# fonts ("Montserrat[wght].ttf"), which PIL loads at their default weight and so
# would silently render lighter than intended.
FONTS = [
    # (destination filename, source URL, why it is in the set)
    ("Anton-Regular.ttf",
     f"{GOOGLE_FONTS_RAW}/ofl/anton/Anton-Regular.ttf",
     "heavy condensed — the closest open substitute for Impact"),
    ("ArchivoBlack-Regular.ttf",
     f"{GOOGLE_FONTS_RAW}/ofl/archivoblack/ArchivoBlack-Regular.ttf",
     "wide ultra-bold sans — high legibility captions"),
    ("Poppins-Bold.ttf",
     f"{GOOGLE_FONTS_RAW}/ofl/poppins/Poppins-Bold.ttf",
     "geometric sans — clean modern captions"),
    ("BebasNeue-Regular.ttf",
     f"{GOOGLE_FONTS_RAW}/ofl/bebasneue/BebasNeue-Regular.ttf",
     "tall narrow caps — fits long lines in a 9:16 frame"),
]

LICENSE_NOTE = """\
Fonts in this directory are fetched by scripts/fetch_fonts.py from the official
Google Fonts repository (https://github.com/google/fonts) and are licensed under
the SIL Open Font License 1.1, which permits redistribution and embedding in
rendered video.

They exist so subtitle style presets look identical on Windows, macOS and Linux.
System fonts (Impact, Helvetica, Arial) are NOT portable and must not be
referenced by presets meant to travel between machines.
"""


def fetch(url: str, destination: Path) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": "shorts-generator/fetch-fonts"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        print(f"  FAILED  {destination.name}: {exc}")
        return False

    if len(data) < 1024:
        print(f"  FAILED  {destination.name}: response too small ({len(data)} bytes)")
        return False

    destination.write_bytes(data)
    print(f"  ok      {destination.name}  ({len(data) // 1024} KB)")
    return True


def main() -> int:
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    (FONTS_DIR / "README.md").write_text(LICENSE_NOTE, encoding="utf-8")

    print(f"Fetching portable fonts into {FONTS_DIR}")
    succeeded = 0
    for filename, url, purpose in FONTS:
        destination = FONTS_DIR / filename
        if destination.exists() and destination.stat().st_size > 1024:
            print(f"  cached  {filename}")
            succeeded += 1
            continue
        print(f"  ...     {filename} — {purpose}")
        if fetch(url, destination):
            succeeded += 1

    print(f"\n{succeeded}/{len(FONTS)} fonts available in {FONTS_DIR}")
    if succeeded == 0:
        print("No fonts fetched. The app falls back to system fonts, which are not portable.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
