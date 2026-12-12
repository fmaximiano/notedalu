"""O tema do Streamlit (.streamlit/config.toml) precisa espelhar os tokens de notedalu/ui/tokens.css."""
import re
from pathlib import Path

from notedalu import ui

CONFIG = Path(__file__).resolve().parent.parent / ".streamlit" / "config.toml"


def test_config_colors_mirror_tokens():
    pairs = re.findall(r'=\s*"(#[0-9a-fA-F]{6})"\s*#\s*--color-([a-z0-9-]+)', CONFIG.read_text(encoding="utf-8"))
    assert len(pairs) >= 10
    for value, token in pairs:
        assert value.lower() == ui.color(token).lower(), f"--color-{token}: config {value}, tokens {ui.color(token)}"


def test_group_labels_are_readable():
    for i in range(1, 10):
        background = ui.color(f"group-{i}")
        assert ui.contrast(background, ui.color(ui.text_on(background))) >= 4.5


def test_stylesheet_inlines_without_imports():
    css = ui.stylesheet()
    assert "@import" not in css and "--color-ink" in css and css.lstrip().startswith(":root")
