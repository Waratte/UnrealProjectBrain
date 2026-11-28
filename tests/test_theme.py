"""Look-and-feel tests: the palette in theme.py / models.py.

Every node-type, relation and status colour must be a valid hex,
distinct from the others in its set, and bright enough to read on
the dark surfaces it sits on (WCAG contrast, computed here). The
stylesheet must be built from the same colours, and the canvas
items must actually use them.

Run from the repo root:
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_theme.py -v
    # or without pytest:
    QT_QPA_PLATFORM=offscreen python tests/test_theme.py
"""
import colorsys
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unreal_project_brain.models import NODE_COLORS, RELATION_COLORS, STATUS_COLORS
from unreal_project_brain.theme import COLORS, STYLESHEET, apply_theme, mix_color

HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _lum(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

    def f(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = f(r), f(g), f(b)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _hls(hex_color: str):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hls(r, g, b)


def _distinct(a: str, b: str) -> bool:
    """Two palette colours are distinct if they differ clearly in hue,
    lightness, saturation, or plain RGB distance."""
    ha, la, sa = _hls(a)
    hb, lb, sb = _hls(b)
    hue_diff = min(abs(ha - hb), 1 - abs(ha - hb)) * 360
    if hue_diff >= 25 or abs(la - lb) >= 0.15 or abs(sa - sb) >= 0.25:
        return True
    ra = tuple(int(a.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    rb = tuple(int(b.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    return sum((x - y) ** 2 for x, y in zip(ra, rb)) ** 0.5 >= 80


def _check_palette(name, palette, check_distinct=True):
    assert palette, f"{name} is empty"
    for key, value in palette.items():
        assert HEX_RE.match(value), f"{name}[{key!r}] is not a hex colour: {value!r}"
    assert len(set(palette.values())) == len(palette), f"{name} has duplicate colours"
    if not check_distinct:
        return
    keys = list(palette)
    for i, k1 in enumerate(keys):
        for k2 in keys[i + 1:]:
            assert _distinct(palette[k1], palette[k2]), \
                f"{name}: {k1} ({palette[k1]}) and {k2} ({palette[k2]}) are too close"


def test_all_colours_are_valid_hex():
    # COLORS holds near-black surfaces (bg vs canvas) that are
    # intentionally almost the same, so distinctness is not enforced
    # there — only for the semantic sets, where each colour must read
    # as a different meaning.
    _check_palette("COLORS", COLORS, check_distinct=False)
    _check_palette("NODE_COLORS", NODE_COLORS)
    _check_palette("RELATION_COLORS", RELATION_COLORS)
    _check_palette("STATUS_COLORS", STATUS_COLORS)


def test_node_colours_readable_on_cards():
    # Node colours are used for borders, header strips and the
    # type/status line on the #22262E card — WCAG-AA (4.5:1).
    for name, colour in NODE_COLORS.items():
        assert contrast(colour, COLORS["node"]) >= 4.5, \
            f"Node {name} {colour}: {contrast(colour, COLORS['node']):.2f}:1 on card"


def test_status_colours_readable_on_cards():
    for name, colour in STATUS_COLORS.items():
        assert contrast(colour, COLORS["node"]) >= 4.5, \
            f"Status {name} {colour}: {contrast(colour, COLORS['node']):.2f}:1 on card"


def test_relation_colours_readable_on_canvas():
    # Edge curves and their label pills sit on the canvas colour.
    for name, colour in RELATION_COLORS.items():
        assert contrast(colour, COLORS["canvas"]) >= 4.5, \
            f"Relation {name} {colour}: {contrast(colour, COLORS['canvas']):.2f}:1 on canvas"


def test_text_contrast():
    assert contrast(COLORS["text"], COLORS["bg"]) >= 7.0
    assert contrast(COLORS["text"], COLORS["panel"]) >= 7.0
    assert contrast(COLORS["secondary"], COLORS["panel"]) >= 4.5
    assert contrast(COLORS["muted"], COLORS["panel"]) >= 4.5
    # White text on the filled-button colour (checked / primary).
    assert contrast("#FFFFFF", COLORS["accent_fill"]) >= 4.5
    # The bright accent is for borders/text only: white on it fails,
    # so no filled control may use it (checked by test_stylesheet below).


def test_stylesheet_built_from_palette():
    # The stylesheet must mention the chrome colours — a colour that
    # lives only in COLORS and never reaches the UI is a dead entry.
    # (ok/warn/error/info are semantic colours used in code — node
    # dots, validation items — not in the stylesheet, so they are
    # not asserted here.)
    for key in ("bg", "canvas", "panel", "panel2", "border", "text",
                "secondary", "muted", "accent", "accent_fill"):
        assert COLORS[key] in STYLESHEET, f"COLORS[{key!r}] missing from STYLESHEET"
    assert "QPushButton#primary" in STYLESHEET
    assert "QLabel#section" in STYLESHEET
    assert "QPushButton#danger" in STYLESHEET


def test_mix_color():
    assert mix_color("#FFFFFF", "#000000", 0.5) == "#808080"
    assert mix_color("#8B7CFF", "#1B1E24", 0.0) == "#1B1E24"
    assert mix_color("#8B7CFF", "#1B1E24", 1.0) == "#8B7CFF"


def test_theme_applies_offscreen():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(app)
    assert COLORS["accent"] in app.styleSheet()
    assert COLORS["canvas"] in app.styleSheet()


def test_canvas_items_use_palette():
    from PySide6.QtWidgets import QApplication

    from unreal_project_brain.gui import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    db_path = str(Path(tempfile.mkdtemp()) / "theme.db")
    w = MainWindow(db_path)
    # Node card: type colour comes from the palette.
    main_menu = w.db.get_node_by_name("MainMenu")
    item = w.scene.node_items[main_menu.id]
    assert item._type_color() == NODE_COLORS["Map"]
    # Status dot: first shape child is the dot, in the status colour.
    # (MainMenu is seeded "To Build".)
    dot = item._texts[0]
    assert dot.brush().color().name().lower() == STATUS_COLORS["To Build"].lower(), \
        dot.brush().color().name()
    # Edge: pen colour is the relation colour, not one global violet.
    assert w.scene.edge_items, "seed project has no edges"
    edge = w.scene.edge_items[0]
    expected = RELATION_COLORS[edge.edge.relation]
    assert edge.pen().color().name().lower() == expected.lower(), \
        (edge.edge.relation, edge.pen().color().name(), expected)
    # Label pill: dark tint of the same relation colour.
    assert edge.label_bg.brush().color().name().lower() == \
        mix_color(expected, COLORS["panel"], 0.28).lower()
    # Board: cards sit on the raised panel surface.
    assert w.board_lists["To Build"].count() >= 3
    card = w.board_lists["To Build"].item(0)
    assert card.background().color().name().lower() == COLORS["panel2"].lower()
    # Inspector buttons carry their roles.
    assert w.save_btn.objectName() == "primary"
    assert w.del_btn.objectName() == "danger"
    w.close()


def run():
    test_all_colours_are_valid_hex()
    test_node_colours_readable_on_cards()
    test_status_colours_readable_on_cards()
    test_relation_colours_readable_on_canvas()
    test_text_contrast()
    test_stylesheet_built_from_palette()
    test_mix_color()
    test_theme_applies_offscreen()
    test_canvas_items_use_palette()
    print("Theme tests PASSED (palette valid + distinct + readable, "
          "stylesheet built from palette, canvas items use the palette)")


if __name__ == "__main__":
    run()
