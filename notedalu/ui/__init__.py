"""Sistema visual do Note da Lu.

`tokens.css` é a fonte única das cores e fontes: o CSS injetado na página usa as variáveis e o Python
(gráficos Plotly, tintas de células) lê as mesmas variáveis, convertidas de OKLCH para hex.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSS_FILES = ("tokens.css", "base.css", "app.css")

_DECL = re.compile(r"--([a-z0-9-]+)\s*:\s*([^;]+);")
_OKLCH = re.compile(r"oklch\(\s*([\d.]+)%\s+([\d.]+)\s+([\d.]+)\s*\)")


def _oklch_to_hex(l_pct: float, c: float, h: float) -> str:
    """Converte OKLCH para sRGB hex (com recorte de gama simples)."""
    lightness = l_pct / 100
    a, b = c * math.cos(math.radians(h)), c * math.sin(math.radians(h))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
    )

    def encode(x: float) -> int:
        x = min(1.0, max(0.0, x))
        x = 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055
        return round(x * 255)

    return "#" + "".join(f"{encode(x):02x}" for x in linear)


@lru_cache(maxsize=1)
def tokens() -> dict[str, str]:
    """Todas as variáveis `--color-*` de tokens.css, já em hex; as demais como texto."""
    out: dict[str, str] = {}
    for name, value in _DECL.findall((HERE / "tokens.css").read_text(encoding="utf-8")):
        value = value.strip()
        match = _OKLCH.fullmatch(value)
        out[name] = _oklch_to_hex(*map(float, match.groups())) if match else value
    return out


def color(name: str) -> str:
    """Cor de um token, por exemplo color("ink") para --color-ink."""
    return tokens()[f"color-{name}"]


def _luminance(hex_color: str) -> float:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def text_on(background: str) -> str:
    """Token de texto legível sobre um fundo: papel claro se passar de 4,5:1, senão tinta."""
    return "plate" if contrast(color("plate"), background) >= 4.5 else "ink"


def font(name: str) -> str:
    return tokens()[f"font-{name}"]


def stylesheet() -> str:
    """tokens.css + base.css + app.css, sem os @import (os três vão inline num único <style>)."""
    return _stylesheet(tuple((HERE / f).stat().st_mtime_ns for f in CSS_FILES))


@lru_cache(maxsize=1)
def _stylesheet(_mtimes: tuple) -> str:
    parts = []
    for file in CSS_FILES:
        text = (HERE / file).read_text(encoding="utf-8")
        parts.append("\n".join(line for line in text.splitlines() if not line.startswith("@import")))
    return "\n".join(parts)
