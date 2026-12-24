"""Render blocks to XHTML (EPUB 3 content documents)."""

from __future__ import annotations

from html import escape
from typing import Callable, List, Optional

from ..structure import (
    AnchorBlock, AsideBlock, Block, CaptionBlock, CodeBlock, ContentsBlock, FigureBlock,
    HeadingBlock, ListBlock, ParaBlock, Run, TableBlock, TocNode,
)

HrefFor = Callable[[tuple], Optional[str]]


def _e(text: str) -> str:
    return escape(text, quote=True)


def render_runs(runs: List[Run], href_for: HrefFor) -> str:
    out: List[str] = []
    for r in runs:
        t = _e(r.text)
        if r.code:
            t = f"<code>{t}</code>"
        if r.strong:
            t = f"<strong>{t}</strong>"
        if r.em:
            t = f"<em>{t}</em>"
        if r.link is not None:
            href = href_for(r.link)
            if href:
                t = f'<a href="{_e(href)}">{t}</a>'
        out.append(t)
    return "".join(out)


def _render_steps(runs: List[Run], href_for: HrefFor) -> str:
    """A paragraph with step numbers ("1 ... 2 ...") becomes an ordered list. Text before
    the first number stays a paragraph. Each item keeps its own number as ``value``."""
    lead: List[Run] = []
    items: List[tuple] = []
    for r in runs:
        if r.marker:
            items.append((int(r.text), []))
        elif items:
            items[-1][1].append(r)
        else:
            lead.append(r)
    out: List[str] = []
    lead_html = render_runs(lead, href_for).strip()
    if lead_html:
        out.append(f"<p>{lead_html}</p>")
    lis = []
    for value, body in items:
        body_html = render_runs(body, href_for).strip()
        lis.append(f'<li value="{value}">{body_html}</li>')
    out.append(f"<ol>{''.join(lis)}</ol>")
    return "".join(out)


def _caption_html(kind: str, runs: List[Run], href_for: HrefFor) -> str:
    return f'<p class="caption caption-{kind}">{render_runs(runs, href_for)}</p>'


def render_block(block: Block, href_for: HrefFor) -> str:
    if isinstance(block, ParaBlock):
        if block.kind == "p" and any(r.marker for r in block.runs):
            return _render_steps(block.runs, href_for)
        inner = render_runs(block.runs, href_for)
        if block.kind == "note":
            return f'<aside class="pdf-note"><p>{inner}</p></aside>'
        if block.kind == "annotation":
            return f'<p class="annotation">{inner}</p>'
        cls = ' class="aside-p"' if block.kind == "aside" else ""
        return f"<p{cls}>{inner}</p>"

    if isinstance(block, HeadingBlock):
        level = min(max(block.level, 1), 6)
        return f"<h{level}>{render_runs(block.runs, href_for)}</h{level}>"

    if isinstance(block, CodeBlock):
        parts: List[str] = []
        if block.caption:
            parts.append(_caption_html("listing", block.caption, href_for))
        code = _e("\n".join(block.lines))
        parts.append(f'<pre class="code"><code>{code}</code></pre>')
        return "".join(parts)

    if isinstance(block, ListBlock):
        items = "".join(f"<li>{render_runs(item, href_for)}</li>" for item in block.items)
        return f"<ul>{items}</ul>"

    if isinstance(block, CaptionBlock):
        return _caption_html(block.kind, block.runs, href_for)

    if isinstance(block, FigureBlock):
        cap = ""
        if block.caption:
            cap = f"<figcaption>{render_runs(block.caption, href_for)}</figcaption>"
        return (
            f'<figure><img src="../images/{_e(block.image)}" alt="{_e(block.alt)}"/>{cap}</figure>'
        )

    if isinstance(block, TableBlock):
        cap = ""
        if block.caption:
            cap = f"<caption>{render_runs(block.caption, href_for)}</caption>"
        rows = []
        for i, row in enumerate(block.rows):
            tag = "th" if i == 0 else "td"
            cells = "".join(f"<{tag}>{_e(cell)}</{tag}>" for cell in row)
            rows.append(f"<tr>{cells}</tr>")
        return f'<table class="pdf-table">{cap}{"".join(rows)}</table>'

    if isinstance(block, AnchorBlock):
        return f'<div id="{_e(block.id)}"></div>'

    if isinstance(block, AsideBlock):
        inner = "".join(render_block(b, href_for) for b in block.blocks)
        return f'<aside class="{_e(block.kind)}">{inner}</aside>'

    if isinstance(block, ContentsBlock):
        return render_toc(block.nodes, href_for)

    raise TypeError(f"unknown block type: {type(block).__name__}")


def _toc_items(nodes: List[TocNode], href_for: HrefFor) -> str:
    out: List[str] = []
    for n in nodes:
        href = href_for(("page", n.page)) if n.page is not None else None
        title = _e(n.title)
        link = f'<a href="{_e(href)}">{title}</a>' if href else f"<span>{title}</span>"
        if n.children:
            out.append(f"<li>{link}<ul>{_toc_items(n.children, href_for)}</ul></li>")
        else:
            out.append(f"<li>{link}</li>")
    return "".join(out)


def render_toc(nodes: List[TocNode], href_for: HrefFor) -> str:
    """Nested, clickable contents list. Page numbers are not printed: they depend on the reader."""
    return f'<nav class="contents"><ul>{_toc_items(nodes, href_for)}</ul></nav>'


def chapter_document(title: str, blocks: List[Block], href_for: HrefFor, lang: str) -> str:
    body = "\n".join(render_block(b, href_for) for b in blocks)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
        f' xml:lang="{_e(lang)}" lang="{_e(lang)}">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>{_e(title)}</title>\n"
        '<link rel="stylesheet" type="text/css" href="../styles.css"/>\n'
        "</head>\n"
        "<body>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )


def cover_document(image_name: str, lang: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="'
        f'{_e(lang)}" lang="{_e(lang)}">\n'
        "<head><meta charset=\"utf-8\"/><title>Cover</title>"
        '<link rel="stylesheet" type="text/css" href="../styles.css"/></head>\n'
        '<body class="cover"><div><img src="../images/'
        f'{_e(image_name)}" alt="Cover"/></div></body>\n'
        "</html>\n"
    )
