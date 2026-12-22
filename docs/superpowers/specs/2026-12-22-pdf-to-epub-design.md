# PDF to EPUB Deterministic Converter: Design

Date: 2026-12-22
Status: Approved in conversation on 2026-12-22 (decisions in section 10). Implementation in progress.
Sample: `Learn Concurrent Programming with Go (James Cutajar) (Z-Library).pdf` (329 pages, Manning-style, text layer, no OCR)

## 1. Intent

Build a command-line tool that converts text-based technical book PDFs into reflowable EPUB3 files. The same input and profile always give the same output. The reader can change font size, and the EPUB reflows to any screen and any font size.

The tool is publisher-agnostic. Behaviour comes from a profile file. A profile can be written for any publisher, for a publisher family, or for no publisher at all (the built-in `generic` profile works from font statistics alone).

The project will be published on GitHub, so the repository must be self-contained: all code, profiles, tests, docs and the build files live in it.

Why: the user wants to read books like the sample on an e-reader with adjustable text, keeping code, figures, links and structure intact.

## 2. Goals

1. Save all raster and vector pictures and graphics, with captions.
2. Convert tables to real HTML tables.
3. Convert all body text to real, selectable text whose font size can be changed by the reader.
4. Keep paragraphs as paragraphs (no hard line breaks from the PDF).
5. Code listings become `<pre><code>` blocks with preserved indentation and a changeable font size.
6. Build a content list (table of contents) from chapters and headings.
7. Keep links (internal cross-references and external URLs). Keep annotations that exist in the PDF.
8. Drop repeating running headers and footers and page numbers.
9. Use a reflowable layout so the page count adapts to font size and screen size.

## 3. Non-goals

- OCR for scanned PDFs.
- Fixed-layout EPUB (it would break requirement 9).
- Perfect fidelity for arbitrary publisher layouts. Books outside the profile's rules are reported, not guessed.
- Using an AI model in conversion. Output must be deterministic.
- DRM handling.

## 4. Anti-goals (these would make the tool a failure even if it runs)

- Silent data loss: every dropped element is counted and listed in the QA report.
- Non-determinism: two runs on the same input produce byte-identical EPUBs.
- Invalid EPUB output: the file must pass epubcheck.
- Hard-coded book knowledge in the code: book specifics live only in profile files.

## 5. Constraints

- Machine: macOS (darwin), Homebrew Python 3.14 at `/opt/homebrew/bin/python3`. Docker CLI is installed.
- Dependencies are installed in a project-local virtualenv (`.venv/`, git-ignored). A Dockerfile is provided as the alternative, reproducible runtime.
- Extraction backend in use: PyMuPDF (AGPL). The architecture must allow a second backend (pdfminer.six + pypdfium2, MIT/Apache) to be added later without touching the pipeline.
- Poppler tools are installed (`pdfinfo`, `pdffonts`, `pdfimages`, `pdftotext`, `pdftoppm`). No Python PDF libraries are installed yet; they are part of the build setup.
- The repository was initialised with git on 2026-12-22 (no commits made yet).
- No network calls at conversion time.
- Sample book: 531 x 666 pt pages, single column, 12 chapters in 3 parts, about 185 bookmark entries, 199 listings, 143 figure captions, 55 NOTE and 22 DEFINITION callouts, about 2,900 link annotations, about 100 external URIs.

## 6. Approaches (considered in the conversation)

- **A. Custom deterministic pipeline.** Same engine as C, but book rules are hard-coded. Rejected: every new book needs code changes.
- **B. Off-the-shelf converter plus cleanup scripts (for example Calibre).** Rejected as the main tool: it is expected to flatten code and tables, and it has not been tested here. It may still serve as a comparison baseline.
- **C. Rule engine plus per-book profile. CHOSEN.** The engine is generic. Each book's facts live in a profile file.
- Rejected outright: page-as-image output (violates requirement 3); LLM-based conversion (not deterministic).

## 7. Design

### 7.1 Interface

```
pdf2epub convert <input.pdf> --profile <profile.yaml> -o <output.epub>
```

Outputs:
- `<output.epub>`
- `<output>.qa.json`: counts, unclassified fonts, dropped elements, warnings, and the epubcheck result.

### 7.2 Profile (YAML)

A profile holds:
- `fonts`: map from font-name pattern to role (`body`, `heading1`, `heading2`, `heading3`, `code`, `caption`, `callout`, `header_footer`, `ignore`).
- `running_header` / `page_number`: regex patterns used to drop text.
- `captions`: patterns for `Listing N.M`, `Figure N.M`, `Table N.M`.
- `callouts`: labels such as `NOTE`, `DEFINITION`.
- `images`: minimum width and height in pixels (filters out masks and bullets), colour conversion setting.
- `toc`: source is `outline` (PDF bookmarks), with a fallback to heading detection.
- `hyphenation`: rejoin line-end hyphens.

Profiles can `extends:` another profile; child rules take precedence. Shipped profiles: `generic` (no publisher; roles from font statistics) and `manning` (for the sample's publisher family). Users add their own with `--profile path/to/file.yaml`.

### 7.3 Pipeline

1. **Load.** Open the PDF with the chosen extraction backend (see question Q1). Read page size, bookmarks, link annotations and fonts.
2. **Profile check.** Validate the profile. Report fonts that match no rule as warnings.
3. **Classify spans.** Each text span gets a role from its font name and size. Running headers, page numbers and footers are dropped and counted.
4. **Reading order.** Sort spans by column and then by vertical position. The sample is single column, so this is a simple sort.
5. **Paragraphs.** Group body lines into paragraphs using line spacing and first-line indent. Rejoin line-end hyphens ("sim-" + "ply" becomes "simply") and keep real hyphens that are part of a word.
6. **Headings and TOC.** Headings come from the bookmark tree when available, with heading-role spans as the fallback. Each chapter becomes one XHTML file.
7. **Code blocks.** Consecutive `code`-role lines form one block. Leading spaces are restored from each line's x-position. Listing captions attach to the block.
8. **Callouts.** NOTE and DEFINITION boxes become `<aside>` elements with a class.
9. **Tables.** Detect ruling lines and aligned columns. Build an HTML table. When detection is unreliable, fall back to a cropped image and log a warning.
10. **Images and graphics.**
    - Raster images are extracted at native resolution. Objects below the profile's size threshold are dropped and counted.
    - Vector figures are rendered as region crops at 300 dpi.
    - CMYK images are converted to RGB.
    - Captions are attached as `<figcaption>`.
11. **Links.** Internal link annotations become EPUB links to anchors. Each target gets an anchor id. External URIs stay as external links. Unresolvable destinations are logged.
12. **EPUB writer.** EPUB3 zip with `mimetype` first (stored, not compressed), `META-INF/container.xml`, `content.opf`, `nav.xhtml` (TOC), one XHTML per chapter, `styles.css`, and `images/`.
    - CSS uses `em` for sizes; `pre` scrolls horizontally; body text reflows.
    - No fixed layout.
13. **QA.** Run epubcheck and write the QA report.

### 7.4 Determinism rules

- Sort every collection before output (fonts, spans, links, files).
- Fixed timestamp for EPUB metadata (`SOURCE_DATE_EPOCH` or a value from the profile).
- Book identifier derived from the PDF's SHA-256 hash, not a random UUID.
- No randomness, no time-based names, no network.

### 7.5 Package layout

```
pdf2epub/
  __main__.py          # python -m pdf2epub
  cli.py               # convert, inspect
  model.py             # neutral data types (no PDF library imports)
  profile.py           # load, validate, extends
  backends/
    base.py            # Backend protocol
    pymupdf_backend.py # current backend
  classify.py          # span/line roles
  structure.py         # paragraphs, headings, lists, code, callouts
  figures.py           # figure regions, captions, cover
  tables.py            # table normalisation
  links.py             # link target resolution
  epub/
    writer.py          # EPUB3 packaging, deterministic zip
    xhtml.py           # chapter markup
    css.py
  convert.py           # orchestration
  qa.py
profiles/generic.yaml
profiles/manning.yaml
tests/
README.md
requirements.txt
Dockerfile
```

## 8. Acceptance criteria

Measured on the sample book:

- Listings: 199 code blocks, each with a caption, indentation preserved in a spot-check of 10 listings.
- Figures: 143 figure captions, each with an image or rendered region attached. The vector Figure 1.1 is among them.
- Chapters: 12 chapters and 3 parts in the TOC, matching the bookmark tree.
- Links: at least 95% of the roughly 2,900 internal links resolve to an anchor; all external URIs are kept.
- Running headers and page numbers: zero remaining in the text.
- Hyphens: no line-end hyphen artifacts left in a spot-check of 20 pages.
- Tables: each table found is either a real HTML table or a logged fallback. Count reported in QA.
- epubcheck: no errors.
- Determinism: two runs produce identical output hashes.
- Reader check: opened in an e-reader at three font sizes, with text reflowing and code blocks staying readable.

Test against a second Manning-style book before calling the profile approach proven (see Q2).

## 9. Calls made in this design (the user can change them)

- Language: Python 3.11+.
- CLI: `pdf2epub` command.
- Profile format: YAML, with PyYAML.
- EPUB written directly with `zipfile`, not with a third-party EPUB library.
- Images below 20 x 20 px are dropped as masks or bullets.
- One XHTML file per chapter.
- Vector regions rendered at 300 dpi.
- Output and QA report are written next to each other.

## 10. Decisions (user answers, 2026-12-22)

- **D1. Scope.** Not limited to Manning. Any profile for any type of book, any publisher, or no publisher. The `generic` profile must work with no publisher-specific rules. Profiles can extend other profiles.
- **D2. Extraction library.** Use PyMuPDF now because it is faster and handles images well. Leave architectural space for a pdfminer.six + pypdfium2 backend later. All PDF access goes through a backend interface (section 7.6); nothing outside `pdf2epub/backends/` imports PyMuPDF.
- **D3. Repository.** All code lives in this repository (`/Users/sergey/Jarvis/go-book`), which is a git repository. It is prepared for GitHub publication.
- **D4. Dependencies.** Installed locally in `.venv/`. Docker is provided as the preferred reproducible option.
- **D5. Documentation.** A `README.md` describes usage, profiles, the backend architecture and the licence situation.

## 11. Extraction backend interface (architectural seam)

`pdf2epub/backends/base.py` defines a `Backend` protocol. The pipeline only uses these neutral types from `pdf2epub/model.py`:

- `open(path)`, `close()`, `page_count()`, `page_size(i)`
- `metadata()` → dict (title, author, mod date)
- `outline()` → list of `OutlineItem(level, title, page)`
- `page(i, table_strategy)` → `RawPage(lines, drawings, images, links, tables, notes)`
- `render_region(i, rect, dpi)` → PNG bytes
- `image_size(xref)` (optional)

`Line` holds `Span`s, and each `Span` carries text, font name, size, bold, italic, monospace flag and rectangle. Backends translate their native objects into these types. A pdfminer backend would implement the same protocol.

## 12. What is left to the builder

- Table detection thresholds, tuned on the sample's tables.
- Paragraph spacing thresholds (initial values in the code, tuned on sample pages).
- Choice of epubcheck invocation (Java 25 is present; epubcheck jar needed).

## 13. Implementation status (2026-12-22)

Built and verified on the sample book. See `README.md` for usage.

Verified:
- epubcheck 5.4.0: 0 errors, 0 warnings for both the `manning` and `generic` profiles.
- Deterministic: two runs in one environment give identical bytes (tested), and the macOS venv and the Docker (Linux) image produce identical bytes for the same input (SHA-256 compared).
- Links: 2,872 internal and 42 external link annotations mapped, out of 2,896 in the PDF.
- Figures: 133 of 143 figure captions attached to their pictures. Remaining unattached captions are listed in the QA report.
- Listings: 848 code blocks, of which about 145 carry their listing caption. The rest are console output and one-line commands.
- Headings: 203 with the `manning` profile.

Deviations from the design above (decided during the build):
- **No NCX.** EPUB 3 navigation document only. The NCX produced duplicate-target errors for parts that share a page with their first chapter.
- **PyMuPDF 1.26.7**, not the 2.x line. The 2.x package bundles onnxruntime, numpy and other packages the converter does not use.
- **Tables off for `manning`.** The sample book has no real tables; the line-based finder reported diagrams and code as tables.
- **Hyphen rules.** Line-end hyphens are removed unless the word is in the profile's `hyphen_keep` list or is written with a hyphen elsewhere in the book.
- **Figure lettering** inside a picture is part of the picture. Lettering set in a body font inside a large picture counts as a label of that picture.

Known gaps, also listed in the README: two-column layouts, scanned PDFs, reader check on a physical e-reader not yet done, and the pdfminer.six backend is not implemented yet (the seam is in place).
