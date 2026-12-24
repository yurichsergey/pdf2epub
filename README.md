# pdf2epub

Deterministic conversion of text-based PDF books into reflowable EPUB 3 files.

- Same input and same profile always give byte-identical output.
- Text stays text, so readers can change the font size. Pages reflow to any screen.
- Code listings become `<pre>` blocks that keep their indentation and scale with the font size.
- Figures and graphics are saved as images with their captions. Tables become HTML tables.
- Table of contents comes from the PDF bookmarks. Internal and external links are kept.
- Running headers, footers and page numbers are removed.
- Book-specific rules live in profiles. A profile can target a publisher, a book, or no publisher at all.

No AI is used. Every decision comes from the PDF's text, fonts and drawing geometry plus the profile.

Status: 0.1.0. Tested on one Manning-style book (329 pages, 12 chapters). The output passes
epubcheck with no errors or warnings. Reading the output on a physical e-reader has not been checked yet.

## Quick start

### Option A: local virtual environment

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pdf2epub convert book.pdf -o out/book.epub -p manning --epubcheck
```

### Option B: Docker

```bash
docker build -t pdf2epub .
docker run --rm -v "$PWD:/work" -w /work pdf2epub convert book.pdf -o out/book.epub -p manning
```

The image runs `python -m pdf2epub`, so every command below works with either option.

## Commands

```bash
# convert a PDF (writes the EPUB and <output>.qa.json)
pdf2epub convert book.pdf -o out/book.epub -p generic
pdf2epub convert book.pdf -o out/book.epub -p path/to/my-profile.yaml --dpi 200 --epubcheck

# list fonts and sizes to help write a profile, plus the bookmark tree
pdf2epub inspect book.pdf --limit 60 --outline 40

# list shipped profiles
pdf2epub profiles

# write everything the converter read and decided into one folder (raw export)
pdf2epub convert book.pdf -o out/book.epub -p manning --raw-dir out/raw
pdf2epub extract book.pdf --raw-dir out/raw -p manning     # raw export only, no EPUB kept
```

`pdf2epub` above means `python -m pdf2epub` when the package is not installed.

Options for `convert`:

| option | meaning |
| --- | --- |
| `-p, --profile` | profile name (`generic`, `manning`) or a path to a YAML file |
| `-o, --output` | output EPUB path |
| `--qa` | QA report path (default `<output>.qa.json`) |
| `--dpi` | figure resolution, overrides the profile |
| `--backend` | PDF backend (currently `pymupdf`) |
| `--epubcheck` | run epubcheck if installed, and add the result to the QA report |
| `--raw-dir` | also write the raw export (see below) to this folder |

## Profiles

A profile is a YAML file. Every key is optional.

- `generic` makes no publisher assumptions. Roles come from font statistics: monospace text is code, text larger than the body size is a heading. It works on any PDF, but it is less accurate than a profile written for the book: on the sample it reports 454 headings (the `manning` profile gives 203).
- `manning` extends `generic` with the font names and captions used by Manning Publications.

Use `pdf2epub inspect` to see the fonts of a new book, then write a profile:

```yaml
# profiles/my-publisher.yaml
name: my-publisher
extends: generic            # optional; child rules take precedence
language: en
fallback: auto              # auto: unmatched text gets a role from font statistics; body: everything else is body

fonts:                      # first matching rule wins
  - {match: '^Minion-Bold$', min_size: 12, role: h1}   # regex on the font name, optional size range
  - {match: 'Courier', role: code}
  - {match: 'Minion', role: body}
  - {match: 'Univers', role: figure_text}              # lettering inside figures

captions:                   # regular expressions on the start of a line
  figure: '^Figure\s+\d+'
  listing: '^Listing\s+\d+'
  table: '^Table\s+\d+'
  max_size_ratio: 0.95      # a caption is set smaller than body text

callout_labels: [NOTE, TIP, WARNING]   # boxes that start with these words

running_head:
  band_top: 40              # points from the top edge: text in this band is dropped
  band_bottom: 40
  patterns: []              # extra regexes for running heads near the edge
  page_number: '^\s*\d{1,4}\s*$'

images:
  min_px: 20                # smaller images are treated as masks or bullets
  dpi: 300                  # resolution for rendered figure regions

tables:
  strategy: lines_strict    # PyMuPDF table strategy; null disables table detection

paragraph:
  indent_pt: 6              # first-line indent that starts a paragraph
  line_break_factor: 1.6    # vertical gap (times font size) that starts a paragraph

# Chapter openers: a line this large (pt) marks the opener page; skip_art drops
# decorative graphics on that page (the numeral beside the title).
chapter_opener:
  min_size: 24
  skip_art: true

# Boxed sidebars become their own block. The continued_label is removed when a sidebar
# carries over the page break.
sidebars:
  continued_label: "(continued)"
  min_width: 200
  min_height: 40

# Chapter files whose title matches these regexes are replaced by a generated, clickable
# contents list from the bookmarks (no printed page numbers).
generated_contents:
  - '^contents$'

hyphenation: true           # rejoin words split at a line end
hyphen_keep: [high-throughput]   # words that keep their hyphen at a line end
cover: true                 # a full-page image on page 1 becomes the cover
links: true
notes: true                 # keep PDF text annotations that have content
listing_comments:           # notes tied to a listing line by an arrow or bracket
  marker: "//"             # comment marker of the language ("#" for Python)
  width: 60                # characters per comment line, indent included
metadata:                   # optional overrides
  title: null
  author: null
```

Run it with `pdf2epub convert book.pdf -p profiles/my-publisher.yaml -o out/book.epub`.

Roles understood by the profile: `body`, `h1`, `h2`, `h3`, `code`, `caption`, `figure_text`, `ignore`.

## Output

Formatting rules that the converter applies to every book (not per publisher):

- A paragraph ends where the text does: a line that stops well short of the column edge
  ends a paragraph, but only in justified text. Ragged text (copyright pages) stays together.
- A line that starts in lower case continues the paragraph before it (this also repairs
  paragraphs broken by a picture, an indented step list, or a sidebar).
- Text carried over a page break inside a box continues the same box.
- Listing lines keep their indentation even where the PDF positions them by x instead of spaces.
- Step numbers written inside running text ("1 ... 2 ...") become an ordered list, numbered as in the book.
- A note that an arrow or bracket ties to a listing line is written into the listing as a comment
  (`// ...`) above that line, at the same indent. The arrow is found from the drawing, so the note
  goes on the line it points at. A note that no arrow or bracket ties to a listing line stays a
  paragraph after the listing, and never mixes into the code.
- Code wraps on narrow screens instead of being cut off; indentation is kept.
- A picture that covers a line of text (5 percent or more of it) is not exported; the words
  stay as text.

`out/book.epub` is an EPUB 3 package. Its contents are a navigation document (`text/nav.xhtml`), one XHTML file per chapter (split at the bookmarks), `styles.css`, and `images/`. No NCX: EPUB 3 readers use the navigation document.

`out/book.epub.qa.json` is the report for the conversion. Check these fields first:

- `formatting`: the paragraph audit. `lowercase_start`, `fragments_under_40_chars`,
  `one_or_two_chars` and `ending_in_hyphen` should be close to zero. `word_recall` is the share of
  the PDF's words found in the shipped XHTML (measured on the output, not on the blocks).
- `counts`: paragraphs, headings, code blocks, figures, sidebars, tables, links.
- `ornaments_skipped`: tiny unlabelled graphics (rules, arrows, bracket lines next to listings)
  that were not exported. Their text, when it is text, is kept as an annotation paragraph.
- `code_comments`: notes written into listings, by how their target was found: `arrow`, `bracket`,
  `position`.
- `annotations_left_as_paragraphs`: notes that no listing line could be matched to.
- `figure_regions_beside_code`: unlabelled pictures that shared rows with a listing and were not drawn.
- `figures_extracted`, `figure_regions_skipped`, `figure_regions_over_text`: figure detection results.
- `unattached_caption_samples`: captions that did not attach to a figure or listing. These show where detection missed something.
- `unmatched_fonts`: fonts no profile rule covered. Add a rule if one of them carries real text.
- `running_head_samples`: text removed as running heads. Check that nothing real was removed.
- `epubcheck`: present when `--epubcheck` was used.

## Raw export

`--raw-dir` (or `pdf2epub extract`) writes everything the converter read and decided into one
folder. Nothing in the EPUB depends on it; it exists so you can check the extraction yourself:

```
out/raw/
  README.txt                    what each file is
  qa.json  metadata.json  outline.json  links.json  annotations.json
  text/       page-0001.txt ...   plain text per page; all.txt
  pages/      page-0001.json ...  every line: text, role, status, and each span's font, size, box
  fonts/      usage.json          every font and size: characters and the roles they got
              fonts.json          embedded fonts and the pages they appear on
              files/              the embedded font programs as stored in the PDF
  images/     images.json         every image object, the pages it appears on
              native/             the images exactly as stored in the PDF
  figures/    figures.json, *.png the regions rendered into the EPUB
  blocks/     chapter-001.json    the structured blocks before XHTML
```

The `status` of a line says what happened to it: `flow` (became text), `dropped:running-head`,
`cover`, `consumed:figure`, `consumed:table`, `consumed:callout`, `consumed:sidebar`, `annotation`,
`code-comment` (a note written into a listing as a comment).

## How it works

Each stage is a module. `convert.py` only wires them together.

| stage | module | what it does |
| --- | --- | --- |
| read | `backends/` | lines with fonts and positions, drawings, images, links, tables, annotations, outline |
| join | `lines.py` | joins fragments that share a baseline ("Listing 2.1" + title) |
| classify | `classify.py` | role per line: profile font rules, then font statistics |
| bands | `convert.py` | drops running heads and page numbers |
| cover | `convert.py` | a full-page image on page 1 becomes the cover |
| figures | `figures.py` | clusters drawings and images, attaches captions, renders the regions |
| notes | `codenotes.py` | finds the listing line an arrow or bracket note points at, and writes the note as a comment |
| tables | `tables.py`, backend | detected tables, checked for false positives |
| structure | `structure.py` | paragraphs, headings, code, lists, callouts, hyphens, inline formatting, links |
| chapters | `convert.py` | splits the flow at outline entries |
| EPUB | `epub/` | XHTML, navigation document, OPF, CSS, deterministic zip |
| QA | `qa.py`, `convert.py` | report and optional epubcheck |

### Backends (the extraction library is replaceable)

Only `pdf2epub/backends/` may import a PDF library. The rest of the code uses the neutral types in `pdf2epub/model.py`.

The protocol is in `pdf2epub/backends/base.py`:

- `open`, `close`, `page_count`, `metadata`, `outline`
- `page(index, table_strategy)` returns a `RawPage` with lines, drawings, images, links, tables and notes
- `render_region(index, rect, dpi)` returns PNG bytes

The current backend is `pymupdf_backend.py`. A future `pdfminer_backend.py` (pdfminer.six for text, pypdfium2 for rendering) needs to implement the same methods and be registered in `pdf2epub/backends/__init__.py`. Nothing else changes.

### Determinism

- Output entries have fixed timestamps and a fixed order.
- The book identifier is a UUID derived from the SHA-256 of the input PDF.
- The modified date comes from the PDF's own date, not from the clock.
- Images are rendered from the PDF with fixed parameters.

The same input, profile, backend version and PyMuPDF version give the same bytes. Pin the PyMuPDF version (done in `requirements.txt`) because rendering details can change between releases.

## Known limitations

- **Listing annotations:** the arrow or bracket itself is not exported; the note's words are the
  comment. A note that points at several lines is written once, above the first of them. A bracket
  note goes above the first line the bracket spans, which can be the line above the one the note
  describes when the bracket is long. A picture that shares rows with a listing is not drawn.
- **Listing indentation:** in some listings the margin is taken from the most common line, so lines
  indented past that margin can sit flush left. The comments follow the code's indent.
- **Unattached captions:** a few captions (about 20 on the sample) are not attached to their listing or
  picture; they stay as caption paragraphs. `unattached_caption_samples` lists them.
- **Two-column layouts** are not supported.

- **Figures are found by geometry.** A picture is the drawing between the text above it and its caption. A caption set far from its picture stays unattached and is listed in the QA report.
- **Hyphenation** at a line end is removed, except for words in `hyphen_keep` and for compounds that the book writes with a hyphen elsewhere. Other words that are really hyphenated can lose the hyphen. Add them to `hyphen_keep`.
- **Single-line shell commands** become one-line code blocks. Some are console output, which is correct, but it means the code block count is higher than the number of captioned listings.
- **Tables:** the `generic` profile uses PyMuPDF's line-based table finder, which can report diagrams as tables. On the sample book it finds 4 such false positives. The `manning` profile turns table detection off. Check `counts.tables` in the QA report and set `tables.strategy: null` in your profile if it is wrong.
- **Columns:** text is read as a single column. Two-column books need a profile option that is not implemented yet.
- **Scanned PDFs** (no text layer) are not supported. There is no OCR.
- **Fixed-layout EPUB** is never produced, because it would break reflowing.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

- `tests/test_units.py` covers profiles, line joining, hyphenation, paragraphs, code blocks and tables.
- `tests/test_end_to_end.py` builds a small PDF with a heading, paragraphs, code, a figure, links and an outline, converts it, and checks the result. It also converts twice and compares the bytes.
- The sample book test runs only if the PDF is in the repository folder. The PDF is not committed (see Licence).

## Licence and sample files

- PyMuPDF is licensed under AGPL-3.0 or a commercial licence. Distributing software that uses it can require AGPL-3.0 for that software. Decide this before publishing binaries or a hosted service. A backend based on pdfminer.six (MIT) and pypdfium2 (Apache-2.0 or BSD) is the planned alternative.
- The sample PDF used during development is copyrighted and is excluded by `.gitignore`. Do not commit books you do not have the right to share.

## Roadmap

- pdfminer.six + pypdfium2 backend (same protocol).
- Two-column layout option in profiles.
- Profile for more publishers, with a test book for each.
- Optional page-list (`page-map`) that maps EPUB locations to the printed page numbers.
