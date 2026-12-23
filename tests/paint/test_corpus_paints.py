"""The merge gate: every collected page rasterizes without raising.

The counterpart of `tests/layout/test_corpus_lays_out.py`, same shape and
same reason. `CLAUDE.md` names the corpus-wide smoke run as the one piece
of Phase 3's discipline that carries into Phase 4, because it is what would
have caught the flex defect that shipped through review: Phase 3 was green
against three pages and the first 79-page run found 12 crashes across 7 of
9 strata, and the minimal synthetic reproduction of the failing container
*passes*.

**This checks termination, not correctness.** Correctness is the PNGs, and
the PNGs are looked at -- `scripts/paint_report.py` writes all 79. That is
the floor, and the floor is where the last defect was.

Two failure modes are reported separately, per `CLAUDE.md`'s rule that a
cross-stage comparison must distinguish wrong output from wrong input: a
page that fails to lay out never reaches paint, and calling that a paint
failure would attribute a layout defect to the wrong stage.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts")]

from tests.support.marks import requires_corpus  # noqa: E402

COLLECTION = "2026-08-29-survey"


def _pages():
    try:
        from corpus import load_collection

        return load_collection(COLLECTION).pages
    except (FileNotFoundError, ImportError):
        return []


@requires_corpus
def test_every_collected_page_paints():
    from mayshay.cssparse.cascade import style_document
    from mayshay.cssparse.media import Viewport
    from mayshay.htmlparse.treebuilder import TreeBuilder
    from mayshay.layout.block import layout_document
    from mayshay.layout.boxtree import build_box_tree
    from mayshay.paint import render

    pages = _pages()
    if not pages:
        pytest.skip(f"collection {COLLECTION} not on disk")

    viewport = Viewport(1280.0, 1024.0)
    upstream = []
    failures = []
    for page in pages:
        try:
            document = TreeBuilder(page.html()).build()
            style_document(document, [], viewport, external_css=page.external_css())
            root, _ = build_box_tree(document)
            layout_document(root, viewport)
        except Exception as exc:  # noqa: BLE001 -- an upstream raise, not ours
            upstream.append(f"{page.slug}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        try:
            image, _ = render(
                root,
                viewport,
                document=document,
                css_sources=list(page.external_css().values()),
            )
        except Exception as exc:  # noqa: BLE001 -- any raise is the failure
            failures.append(f"{page.slug}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        if image.size[0] <= 0 or image.size[1] <= 0:
            failures.append(f"{page.slug}: produced a {image.size} image")

    assert not upstream, (
        f"{len(upstream)} of {len(pages)} pages do not reach paint at all; "
        "that is a layout failure and tests/layout/test_corpus_lays_out.py "
        "owns it:\n  " + "\n  ".join(upstream)
    )
    assert not failures, (
        f"{len(failures)} of {len(pages)} collected pages do not paint:\n  "
        + "\n  ".join(failures)
    )
