"""The seam between `paint.displaylist` and `paint.raster`, as a test.

The plan's first structural requirement: the display list is its own layer.
`displaylist` decides what and in what order and **imports no Pillow**;
`raster` consumes the list and knows nothing about boxes, styles or the
DOM. Both halves of that are checkable, and a boundary nothing checks is a
comment.

These are import-graph assertions, deliberately. A test that only exercised
behaviour would keep passing on the day someone reaches through the seam
for one convenient thing -- Pillow's text measurement, say, which is the
specific mistake this whole phase is arranged to prevent.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "mayshay" / "paint"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_display_list_names_no_pillow_import():
    names = _imported_modules(SRC / "displaylist.py")
    assert not [n for n in names if n.split(".")[0] in {"PIL", "Pillow"}], names


def test_the_display_list_pulls_in_no_pillow_when_imported():
    """The source check above is necessary and not sufficient.

    An indirect import would satisfy it and still put a rasterizer behind
    every ordering test. Loaded by file path so the package's `__init__`
    -- which is the stage entry point and legitimately needs Pillow --
    does not run and mask the answer.
    """
    probe = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('dl', {str(SRC / 'displaylist.py')!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        # `dataclasses` resolves a field's type through `sys.modules`, so a
        # module executed outside it cannot define one.
        "sys.modules['dl'] = module\n"
        "spec.loader.exec_module(module)\n"
        "assert module.build is not None\n"
        "print(sorted(n for n in sys.modules if n.split('.')[0] == 'PIL'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]", result.stdout


def test_the_rasterizer_names_no_box_style_or_dom_import():
    """`raster` gets rectangles, colours and strings, and nothing else.

    `mayshay.layout.text` is the one exception and it is the point of the
    exception: the font seam. Its `font_metrics` and `FONT_PATH` are how
    the rasterizer places glyphs at the advances layout measured instead of
    asking Pillow, which is `docs/measurement-hazards.md` instance two.
    """
    names = _imported_modules(SRC / "raster.py")
    forbidden = {
        "mayshay.dom",
        "mayshay.dom.node",
        "mayshay.cssparse",
        "mayshay.cssparse.cascade",
        "mayshay.cssparse.values",
        "mayshay.layout.boxtree",
        "mayshay.layout.used",
        "mayshay.layout.linebox",
        "mayshay.layout.block",
    }
    assert not (names & forbidden), names & forbidden
    assert "mayshay.layout.text" in names


def test_nothing_in_the_engine_asks_pillow_how_wide_text_is():
    """`docs/measurement-hazards.md` instance two, as a grep.

    Pillow hints every glyph advance to a whole pixel: `"Hello world"` at
    16px is 81.0 from `getlength` against 79.1406 from the font's `hmtx`.
    A single call anywhere under `src/mayshay/` would put that error back
    into a width, and `test_font_agreement.py` would not necessarily see
    it -- it tests the path paint takes, not the paths it could take.
    """
    root = SRC.parent
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for measurement in ("getlength", "getsize", "textlength", "textsize"):
            if measurement + "(" in text:
                offenders.append(f"{path.relative_to(root)}: {measurement}")
    assert not offenders, offenders
