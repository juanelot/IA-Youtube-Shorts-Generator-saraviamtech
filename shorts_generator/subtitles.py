"""Subtitle styling, layout and drawing — one renderer, three consumers.

The burn loop, the still-frame preview endpoint and the browser's live canvas
overlay all go through the functions here. That is the whole point: a preview
cannot drift from the final video if it is produced by the same code.

  * ``SubtitleStyle``   — every knob a preset can set
  * ``build_groups``    — word events chunked into displayed groups
  * ``layout``          — where each word lands, in pixels (PIL metrics)
  * ``draw``            — paint a laid-out group onto an RGB image

``layout`` returns plain numbers, so the browser can draw an animated preview on
a <canvas> using boxes computed by Python rather than guessing at font metrics
it cannot reproduce.
"""
import bisect
from dataclasses import asdict, dataclass, field, replace
from typing import Dict, List, Optional, Sequence, Tuple

from . import runtime

RGB = Tuple[int, int, int]

_PUNCTUATION = ".,!?¿¡\"'—-…:;"


@dataclass(frozen=True)
class SubtitleStyle:
    """A subtitle look. Defaults reproduce the original hardcoded appearance.

    ``font`` is a logical family key (``impact``) or a filename in ``fonts/``.
    Absolute paths work too but do not survive a move to another machine.
    """
    font: str = "impact"
    # Font size as a fraction of the crop width; the original code used
    # crop_w // 10, then shrank until the word "SAMPLE" fit.
    font_scale: float = 0.10
    min_font_px: int = 16
    autoshrink: bool = True

    base_color: RGB = (255, 255, 255)
    active_color: RGB = (255, 230, 0)
    stroke_color: RGB = (0, 0, 0)
    # Stroke width as a fraction of font size (original: font_size // 14).
    stroke_scale: float = 1 / 14
    min_stroke_px: int = 2

    group_size: int = 4
    uppercase: bool = False

    # Position, as fractions of the crop box.
    margin_bottom: float = 0.08
    h_padding: float = 0.06
    line_spacing: int = 4

    # Optional rounded box behind the text (Opus-style "boxed" captions).
    background_color: Optional[RGB] = None
    background_opacity: float = 0.55
    background_padding: float = 0.35   # of font size
    background_radius: float = 0.25    # of font size

    enabled: bool = True

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict]) -> "SubtitleStyle":
        """Build a style from untrusted input, ignoring unknown keys."""
        if not data:
            return cls()
        fields = {f for f in cls.__dataclass_fields__}
        clean: Dict = {}
        for key, value in data.items():
            if key not in fields:
                continue
            if key.endswith("_color") and value is not None:
                clean[key] = _coerce_color(value)
            else:
                clean[key] = value
        try:
            return cls(**clean)
        except TypeError:
            return cls()

    def merged(self, overrides: Optional[Dict]) -> "SubtitleStyle":
        if not overrides:
            return self
        return replace(self, **SubtitleStyle.from_dict({**self.to_dict(), **overrides}).to_dict())


def _coerce_color(value) -> Optional[RGB]:
    """Accept (r,g,b), [r,g,b] or '#rrggbb'."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) == 3:
            text = "".join(c * 2 for c in text)
        if len(text) == 6:
            try:
                return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
            except ValueError:
                return None
        return None
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return tuple(max(0, min(255, int(c))) for c in value[:3])  # type: ignore[return-value]
    return None


def color_to_hex(color: Optional[RGB]) -> Optional[str]:
    if color is None:
        return None
    return "#{:02x}{:02x}{:02x}".format(*color)


# ── presets ──────────────────────────────────────────────────────────────────

BUILTIN_PRESETS: Dict[str, Dict] = {
    "classic": {
        "label": "Clásico — blanco con palabra activa amarilla",
        "style": {},  # the defaults
    },
    "boxed": {
        "label": "Caja — fondo oscuro translúcido, alta legibilidad",
        "style": {
            "font": "bold-sans",
            "font_scale": 0.085,
            "active_color": (255, 214, 10),
            "background_color": (0, 0, 0),
            "background_opacity": 0.6,
            "margin_bottom": 0.12,
        },
    },
    "lower-third": {
        "label": "Lower third — discreto, cerca del borde inferior",
        "style": {
            "font": "geometric",
            "font_scale": 0.062,
            "group_size": 6,
            "active_color": (120, 220, 255),
            "margin_bottom": 0.05,
            "stroke_scale": 1 / 18,
        },
    },
    "punch": {
        "label": "Punch — mayúsculas condensadas, centrado alto",
        "style": {
            "font": "condensed",
            "font_scale": 0.135,
            "group_size": 3,
            "uppercase": True,
            "active_color": (255, 92, 92),
            "margin_bottom": 0.22,
        },
    },
}


def preset_style(name: str) -> SubtitleStyle:
    preset = BUILTIN_PRESETS.get(name)
    return SubtitleStyle.from_dict(preset["style"]) if preset else SubtitleStyle()


# ── grouping ─────────────────────────────────────────────────────────────────

def build_groups(word_events: Sequence[Dict], group_size: int = 4) -> List[Dict]:
    """Chunk word events into the groups displayed together.

    Computed once per clip. Doing this per frame — as the original did — is an
    O(words) scan on every one of thousands of frames.
    """
    groups: List[Dict] = []
    current: List[Dict] = []
    size = max(1, int(group_size))
    for event in word_events or []:
        word = str(event.get("word", "")).strip()
        if not word:
            continue
        try:
            start, end = float(event["start"]), float(event["end"])
        except (KeyError, TypeError, ValueError):
            continue
        current.append({"word": word, "start": start, "end": end})
        if len(current) >= size:
            groups.append({"start": current[0]["start"], "end": current[-1]["end"], "words": current})
            current = []
    if current:
        groups.append({"start": current[0]["start"], "end": current[-1]["end"], "words": current})
    return groups


def sorted_words(word_events: Sequence[Dict]) -> List[Dict]:
    cleaned = [
        {"word": str(w.get("word", "")).strip(), "start": float(w["start"]), "end": float(w["end"])}
        for w in (word_events or [])
        if str(w.get("word", "")).strip()
    ]
    return sorted(cleaned, key=lambda w: w["start"])


def lookup(items: Sequence[Dict], starts: Sequence[float], t: float) -> Optional[Dict]:
    """Last item whose [start, end] window contains ``t``. Items must be sorted."""
    if not items:
        return None
    index = bisect.bisect_right(starts, t) - 1
    if index < 0:
        return None
    candidate = items[index]
    return candidate if candidate["start"] <= t <= candidate["end"] else None


def normalise(word: str) -> str:
    return word.strip(_PUNCTUATION).lower()


# ── layout ───────────────────────────────────────────────────────────────────

@dataclass
class LayoutContext:
    """Font metrics resolved once per clip, reused for every frame."""
    style: SubtitleStyle
    font_path: str
    font_size: int
    stroke: int
    crop_w: int
    crop_h: int
    max_text_w: int
    line_height: int
    space_w: int
    font: object = field(repr=False, default=None)


def make_context(style: SubtitleStyle, crop_w: int, crop_h: int) -> LayoutContext:
    """Resolve font and metrics for a crop box. Raises if no font is usable."""
    from PIL import ImageFont  # imported lazily so the API layer can skip Pillow

    font_path = runtime.resolve_font(style.font)
    h_padding = int(crop_w * style.h_padding)
    max_text_w = max(1, crop_w - h_padding * 2)

    font_size = max(style.min_font_px, int(crop_w * style.font_scale))
    if style.autoshrink:
        while font_size > style.min_font_px:
            probe = ImageFont.truetype(font_path, font_size)
            box = probe.getbbox("SAMPLE")
            if (box[2] - box[0]) <= max_text_w:
                break
            font_size -= 2

    font = ImageFont.truetype(font_path, font_size)
    stroke = max(style.min_stroke_px, int(font_size * style.stroke_scale))
    return LayoutContext(
        style=style,
        font_path=font_path,
        font_size=font_size,
        stroke=stroke,
        crop_w=crop_w,
        crop_h=crop_h,
        max_text_w=max_text_w,
        line_height=font_size + stroke * 2 + style.line_spacing,
        space_w=font.getbbox(" ")[2],
        font=font,
    )


def _display(word: str, style: SubtitleStyle) -> str:
    return word.upper() if style.uppercase else word


def wrap(words: Sequence[str], context: LayoutContext) -> List[List[str]]:
    """Greedy wrap using real glyph widths."""
    lines: List[List[str]] = []
    current: List[str] = []
    current_w = 0
    for word in words:
        box = context.font.getbbox(word)
        width = box[2] - box[0]
        extra = (context.space_w + width) if current else width
        if current and current_w + extra > context.max_text_w:
            lines.append(current)
            current = [word]
            current_w = width
        else:
            current.append(word)
            current_w += extra
    if current:
        lines.append(current)
    return lines


def layout(words: Sequence[str], context: LayoutContext) -> Dict:
    """Compute pixel boxes for a group of words.

    Returned shape (also sent to the browser for the canvas overlay):
        {"font_size", "stroke", "line_height", "block": {...},
         "words": [{"text","x","y","w","h","line"}, ...]}
    """
    style = context.style
    display_words = [_display(w, style) for w in words]
    lines = wrap(display_words, context)
    total_h = len(lines) * context.line_height
    y = context.crop_h - int(context.crop_h * style.margin_bottom) - total_h
    block_top = y

    placed: List[Dict] = []
    block_left, block_right = context.crop_w, 0
    for line_index, line_words in enumerate(lines):
        widths = [context.font.getbbox(w)[2] - context.font.getbbox(w)[0] for w in line_words]
        total_w = sum(widths) + context.space_w * (len(line_words) - 1)
        x = (context.crop_w - total_w) // 2
        block_left = min(block_left, x)
        block_right = max(block_right, x + total_w)
        for index, word in enumerate(line_words):
            placed.append({
                "text": word,
                "x": x,
                "y": y,
                "w": widths[index],
                "h": context.font_size,
                "line": line_index,
            })
            x += widths[index] + context.space_w
        y += context.line_height

    return {
        "font_size": context.font_size,
        "stroke": context.stroke,
        "line_height": context.line_height,
        "lines": len(lines),
        "block": {
            "x": block_left,
            "y": block_top,
            "w": max(0, block_right - block_left),
            "h": total_h,
        },
        "words": placed,
    }


# ── drawing ──────────────────────────────────────────────────────────────────

def draw(image, group_words: Sequence[Dict], active_word: Optional[str], context: LayoutContext):
    """Paint a group onto a PIL RGB image, in place. Returns the image."""
    from PIL import ImageDraw

    style = context.style
    if not style.enabled or not group_words:
        return image

    words = [w["word"] for w in group_words]
    placement = layout(words, context)
    canvas = ImageDraw.Draw(image, "RGBA")

    if style.background_color is not None:
        block = placement["block"]
        pad = int(context.font_size * style.background_padding)
        radius = int(context.font_size * style.background_radius)
        rect = (
            block["x"] - pad,
            block["y"] - pad // 2,
            block["x"] + block["w"] + pad,
            block["y"] + block["h"] + pad // 2,
        )
        alpha = int(max(0.0, min(1.0, style.background_opacity)) * 255)
        canvas.rounded_rectangle(rect, radius=radius, fill=(*style.background_color, alpha))

    active = normalise(active_word) if active_word else ""
    for placed in placement["words"]:
        highlighted = bool(active) and normalise(placed["text"]) == active
        fill = style.active_color if highlighted else style.base_color
        canvas.text(
            (placed["x"], placed["y"]),
            placed["text"],
            font=context.font,
            fill=fill,
            stroke_width=context.stroke,
            stroke_fill=style.stroke_color,
        )
    return image


def describe_style(style: SubtitleStyle) -> Dict:
    """JSON-friendly style for the API, with colours as hex for <input type=color>."""
    data = style.to_dict()
    for key in ("base_color", "active_color", "stroke_color", "background_color"):
        data[key] = color_to_hex(data.get(key))
    return data
