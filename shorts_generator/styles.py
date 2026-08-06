"""Named subtitle presets: built-ins plus whatever the user saves.

Built-ins live in code (they ship with the project and cannot be deleted); user
presets are one JSON file each in ``output/styles/``. A preset that references a
bundled font travels between machines untouched; one that points at a system
font path does not, so presets carry a ``portable`` flag.
"""
import re
from pathlib import Path
from typing import Dict, List, Optional

from . import runtime
from .subtitles import BUILTIN_PRESETS, SubtitleStyle, describe_style
from .workspace import read_json, styles_dir, write_json

_SLUG = re.compile(r"[^a-z0-9-]+")


def slugify(name: str) -> str:
    slug = _SLUG.sub("-", (name or "").strip().lower()).strip("-")
    return slug[:48] or "preset"


def _is_portable(style: SubtitleStyle) -> bool:
    """True when the style's font ships with the project rather than the OS."""
    try:
        resolved = Path(runtime.resolve_font(style.font)).resolve()
    except RuntimeError:
        return False
    return runtime.BUNDLED_FONTS_DIR.resolve() in resolved.parents


def _entry(name: str, label: str, style: SubtitleStyle, builtin: bool) -> Dict:
    return {
        "name": name,
        "label": label,
        "builtin": builtin,
        "portable": _is_portable(style),
        "style": describe_style(style),
    }


def list_presets() -> List[Dict]:
    presets = [
        _entry(name, preset["label"], SubtitleStyle.from_dict(preset["style"]), builtin=True)
        for name, preset in BUILTIN_PRESETS.items()
    ]

    directory = styles_dir()
    for path in sorted(directory.glob("*.json")):
        data = read_json(path)
        if not isinstance(data, dict):
            continue
        style = SubtitleStyle.from_dict(data.get("style"))
        presets.append(_entry(path.stem, data.get("label") or path.stem, style, builtin=False))
    return presets


def get_preset(name: str) -> Optional[SubtitleStyle]:
    if name in BUILTIN_PRESETS:
        return SubtitleStyle.from_dict(BUILTIN_PRESETS[name]["style"])
    data = read_json(styles_dir() / f"{slugify(name)}.json")
    if isinstance(data, dict):
        return SubtitleStyle.from_dict(data.get("style"))
    return None


def save_preset(name: str, style: SubtitleStyle, label: Optional[str] = None) -> Dict:
    slug = slugify(name)
    if slug in BUILTIN_PRESETS:
        raise ValueError(f"'{slug}' is a built-in preset name — choose another.")
    write_json(styles_dir() / f"{slug}.json", {
        "version": 1,
        "label": label or name,
        "style": style.to_dict(),
    })
    return _entry(slug, label or name, style, builtin=False)


def delete_preset(name: str) -> bool:
    slug = slugify(name)
    if slug in BUILTIN_PRESETS:
        raise ValueError("built-in presets cannot be deleted")
    path = styles_dir() / f"{slug}.json"
    if not path.is_file():
        return False
    path.unlink()
    return True


def resolve_style(
    preset: Optional[str] = None,
    overrides: Optional[Dict] = None,
) -> SubtitleStyle:
    """Preset (or defaults) with per-request overrides applied on top."""
    base = get_preset(preset) if preset else None
    base = base or SubtitleStyle()
    if not overrides:
        return base
    return SubtitleStyle.from_dict({**base.to_dict(), **overrides})
