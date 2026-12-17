# Mayshay

**A browser engine written from scratch in Python: a hand-rolled HTML tokenizer that follows the WHATWG state machine, a CSS cascade, and a layout engine for block, inline, table and flex boxes — no parsing libraries. 7,158 tests pass on every push, and its text metrics agree with Chrome to within 1/64 px.**

```mermaid
flowchart LR
  A[fetch]:::todo --> B[tokenize] --> C[tree build] --> D[style] --> E[layout] --> F[paint]:::todo
  classDef todo stroke-dasharray:5,opacity:0.5
```

<sub>Solid stages are built; dashed (`fetch`, `paint`) are ahead.</sub>

## Run it

```sh
pip install -e .
pytest                             # 7,158 tests
python scripts/layout_report.py    # build the box tree over the corpus, emit metrics
python scripts/chrome_compare.py   # text advances vs Chrome, to 1/64 px
```

## What's hard about it

- The tokenizer, tree builder and CSS parser are hand-rolled — no `lxml`, no `html.parser`, no `tinycss2`. The one data dependency is `html.entities.html5` as the named-reference table (2,231 entries); the matching logic — longest match, the legacy semicolon rule, numeric remapping — is written by hand.
- Layout does block, inline and line boxes, text measured against a pinned Liberation Sans, CSS 2.1 tables and a Flexbox subset. Every layout number traces to one vendored font file, documented to the metric in [`docs/fonts.md`](docs/fonts.md).
- Floats are deferred on purpose, with the cost measured: they gate a median 6.5% of boxes across a 79-page corpus, about a third on government and non-Latin pages. A stated decision, not an unnoticed gap.

## How it's checked

- **7,158 tests** on every push. The 72 expected failures are strict xfails, each naming the feature it waits on — a fix turns the suite red until its xfail is deleted.
- **html5lib conformance:** 5,691 / 5,707 tokenizer cases (character references, doctypes, raw text); tree construction scoped to `tests1.dat`, 64 / 112.
- **Text widths vs Chrome 151:** advances from the font's own `hmtx` table agree to within one LayoutUnit (1/64 px), except where Chrome kerns.
- **Merge gate:** every page of a 79-page corpus must lay out without raising — the first run caught 12 crashes no unit test could.
- **[`docs/measurement-hazards.md`](docs/measurement-hazards.md):** every figure that was wrong while looking plausible, and the second measurement, taken a different way, that caught it.

## Status

HTML → DOM, CSS → styled tree, and layout are done. Paint, the crawler, and the web-structure analysis the metrics are for are ahead. Floats deferred (cost measured above).

## Test corpus

Conformance tests run against [html5lib-tests](https://github.com/html5lib/html5lib-tests), vendored under `tests/html5lib-tests`:

```sh
git submodule update --init
```

The submodule is pinned to `9329e64` — the last commit that still carries all 60 `.dat` tree-construction fixtures before upstream moved them to web-platform-tests. Do not advance the pin with `git submodule update --remote`: it empties the corpus, and the conformance suite skips rather than fails, so the loss is easy to miss.

---

MIT · [Second Humans](https://github.com/Second-Humans)
