"""Command line: ``pdf2epub convert``, ``pdf2epub inspect``, ``pdf2epub profiles``."""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

from . import __version__
from .backends import available as backends_available
from .backends import get_backend
from .classify import body_size
from .convert import convert
from .profile import PROFILE_DIR, ProfileError, load_profile
from .qa import run_epubcheck, write_report


def _cmd_convert(args: argparse.Namespace) -> int:
    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        print(f"profile error: {exc}", file=sys.stderr)
        return 2
    out = Path(args.output)
    qa_path = Path(args.qa) if args.qa else out.with_suffix(out.suffix + ".qa.json")
    try:
        result = convert(
            args.input,
            profile,
            str(out),
            backend_name=args.backend,
            dpi=args.dpi,
            raw_dir=args.raw_dir,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"conversion failed: {exc}", file=sys.stderr)
        return 1
    qa = result.qa
    if args.epubcheck:
        qa["epubcheck"] = run_epubcheck(str(out))
    write_report(str(qa_path), qa)
    c = qa["counts"]
    print(f"wrote {out}")
    print(
        f"  chapters={qa['chapters']} paragraphs={c.get('paragraphs', 0)} "
        f"headings={c.get('headings', 0)} code={c.get('code_blocks', 0)} "
        f"figures={c.get('figures', 0)} tables={c.get('tables', 0)} "
        f"links={c.get('links_page', 0) + c.get('links_uri', 0)}"
    )
    print(f"  QA report: {qa_path}")
    if qa["unmatched_fonts"]:
        print("  fonts with no profile rule (add them to the profile if they matter):")
        for f in qa["unmatched_fonts"][:8]:
            print(f"    {f['font']} {f['size']}pt  ({f['chars']} chars)")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    import tempfile
    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        print(f"profile error: {exc}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        try:
            result = convert(args.input, profile, str(Path(tmp) / "scratch.epub"),
                             backend_name=args.backend, raw_dir=args.raw_dir)
        except (ValueError, RuntimeError) as exc:
            print(f"extract failed: {exc}", file=sys.stderr)
            return 1
    print(f"raw export written to {args.raw_dir}")
    print(f"  pages={result.qa['pages']} chapters={result.qa['chapters']} "
          f"figures={result.qa['figures_extracted']}")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    backend = get_backend(args.backend)
    backend.open(args.input)
    try:
        n = backend.page_count()
        pages = range(min(n, args.pages)) if args.pages else range(n)
        lines = []
        for i in pages:
            raw = backend.page(i, None)
            lines.extend(raw.lines)
        body = body_size(lines)
        weight: collections.Counter = collections.Counter()
        sample: dict = {}
        for ln in lines:
            for sp in ln.spans:
                k = (sp.font, sp.size, sp.mono, sp.bold, sp.italic)
                weight[k] += len(sp.text.strip())
                sample.setdefault(k, sp.text.strip()[:40])
        print(f"pages inspected: {len(pages)} of {n}; body size: {body} pt")
        print(f"{'chars':>8}  {'pt':>5}  {'font':<36} flags  sample")
        for (font, size, mono, bold, italic), chars in weight.most_common(args.limit):
            flags = ("M" if mono else "-") + ("B" if bold else "-") + ("I" if italic else "-")
            print(f"{chars:8d}  {size:5.1f}  {font:<36} {flags}   {sample[(font, size, mono, bold, italic)]!r}")
        outline = backend.outline()
        print(f"outline entries: {len(outline)}")
        for o in outline[: args.outline]:
            print(f"  {'  ' * (o.level - 1)}{o.title}  (page {o.page + 1})")
        return 0
    finally:
        backend.close()


def _cmd_profiles(_args: argparse.Namespace) -> int:
    for p in sorted(PROFILE_DIR.glob("*.yaml")):
        print(p.stem)
    print(f"(profile files live in {PROFILE_DIR}; or pass any YAML path with --profile)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdf2epub", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    c = sub.add_parser("convert", help="convert a PDF to EPUB 3")
    c.add_argument("input", help="input PDF")
    c.add_argument("-o", "--output", required=True, help="output EPUB path")
    c.add_argument("-p", "--profile", default="generic",
                   help="profile name (generic, manning) or path to a YAML file")
    c.add_argument("--backend", default="pymupdf", choices=backends_available())
    c.add_argument("--dpi", type=int, default=None, help="override figure resolution")
    c.add_argument("--qa", default=None, help="QA report path (default: <output>.qa.json)")
    c.add_argument("--epubcheck", action="store_true",
                   help="run epubcheck if installed and add the result to the QA report")
    c.add_argument("--raw-dir", default=None,
                   help="also write the raw export (text, fonts, images, lines, blocks) to this folder")
    c.set_defaults(func=_cmd_convert)

    x = sub.add_parser("extract", help="write only the raw export of a PDF (no EPUB is kept)")
    x.add_argument("input", help="input PDF")
    x.add_argument("--raw-dir", required=True, help="folder for the raw export")
    x.add_argument("-p", "--profile", default="generic", help="profile name or YAML path")
    x.add_argument("--backend", default="pymupdf", choices=backends_available())
    x.set_defaults(func=_cmd_extract)

    i = sub.add_parser("inspect", help="list fonts and sizes to help write a profile")
    i.add_argument("input", help="input PDF")
    i.add_argument("--backend", default="pymupdf", choices=backends_available())
    i.add_argument("--pages", type=int, default=0, help="inspect only the first N pages")
    i.add_argument("--limit", type=int, default=60, help="rows to print")
    i.add_argument("--outline", type=int, default=40, help="outline entries to print")
    i.set_defaults(func=_cmd_inspect)

    pr = sub.add_parser("profiles", help="list shipped profiles")
    pr.set_defaults(func=_cmd_profiles)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
