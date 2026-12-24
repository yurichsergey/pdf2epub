"""Profiles: all book- or publisher-specific rules live here, not in the code.

A profile is a YAML file. It may ``extends:`` another profile (a built-in
name such as ``generic`` or a path). Child values override parent values.
Font rules are merged so that the child's rules are tried first.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern

import yaml

PROFILE_DIR = Path(__file__).resolve().parent.parent / "profiles"

ROLES = {"body", "h1", "h2", "h3", "code", "caption", "figure_text", "ignore"}


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class FontRule:
    pattern: Pattern
    role: str
    min_size: Optional[float] = None
    max_size: Optional[float] = None

    def matches(self, font: str, size: float) -> bool:
        if not self.pattern.search(font):
            return False
        if self.min_size is not None and size < self.min_size:
            return False
        if self.max_size is not None and size > self.max_size:
            return False
        return True


@dataclass
class Profile:
    name: str
    language: str = "en"
    font_rules: List[FontRule] = field(default_factory=list)
    fallback: str = "auto"             # auto | body
    figure_re: Optional[Pattern] = None
    listing_re: Optional[Pattern] = None
    table_re: Optional[Pattern] = None
    caption_max_ratio: float = 0.95    # caption font size must be below this share of body size
    callout_labels: List[str] = field(default_factory=list)
    running_head_top: float = 0.0      # pt from top edge treated as header band
    running_head_bottom: float = 0.0   # pt from bottom edge treated as footer band
    running_head_patterns: List[Pattern] = field(default_factory=list)
    page_number_re: Optional[Pattern] = None
    image_min_px: int = 20
    dpi: int = 300
    table_strategy: Optional[str] = "lines_strict"
    indent_pt: float = 6.0
    line_break_factor: float = 1.6
    hyphenation: bool = True
    hyphen_keep: List[str] = field(default_factory=list)   # words that keep a line-end hyphen
    opener_min_size: float = 0.0       # a line this large marks a chapter opener page (0 = off)
    opener_skip_art: bool = False      # drop unlabelled graphics on chapter opener pages
    sidebar_continued_label: str = "(continued)"
    sidebar_min_width: float = 200.0   # pt; a box narrower than this is not a sidebar
    sidebar_min_height: float = 40.0   # pt
    listing_comment: str = "//"        # marker that starts a note written into a listing
    listing_comment_width: int = 60    # characters per comment line, indent included
    generated_contents: List[Pattern] = field(default_factory=list)   # chapter titles replaced by a list
    cover: bool = True
    links: bool = True
    notes: bool = True
    title: Optional[str] = None
    author: Optional[str] = None
    source_files: List[str] = field(default_factory=list)


def _compile(value: Any, where: str) -> Optional[Pattern]:
    if value in (None, ""):
        return None
    try:
        return re.compile(str(value))
    except re.error as exc:
        raise ProfileError(f"{where}: bad regex {value!r}: {exc}") from exc


def _merge(parent: Dict[str, Any], child: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(parent)
    for key, value in child.items():
        if key == "fonts":
            out["fonts"] = list(value or []) + list(out.get("fonts", []))
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read_raw(ref: str, seen: tuple) -> Dict[str, Any]:
    candidate = Path(ref)
    if not candidate.suffix:
        candidate = PROFILE_DIR / f"{ref}.yaml"
    elif not candidate.is_absolute() and not candidate.exists():
        candidate = PROFILE_DIR / ref
    if not candidate.exists():
        raise ProfileError(f"profile not found: {ref}")
    key = str(candidate.resolve())
    if key in seen:
        raise ProfileError(f"profile extends cycle at {ref}")
    with candidate.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ProfileError(f"{ref}: top level must be a mapping")
    data.setdefault("name", candidate.stem)
    data["_source"] = key
    parent_ref = data.pop("extends", None)
    if parent_ref:
        parent = _read_raw(str(parent_ref), seen + (key,))
        sources = parent.get("_sources", []) + [key]
        merged = _merge({k: v for k, v in parent.items() if k not in ("_sources",)}, data)
        merged["_sources"] = sources
        return merged
    data["_sources"] = [key]
    return data


def load_profile(ref: str) -> Profile:
    raw = _read_raw(ref, ())
    p = Profile(name=str(raw.get("name", ref)))
    p.source_files = raw.get("_sources", [])

    p.language = str(raw.get("language", "en"))
    p.fallback = str(raw.get("fallback", "auto"))
    if p.fallback not in ("auto", "body"):
        raise ProfileError("fallback must be 'auto' or 'body'")

    for i, rule in enumerate(raw.get("fonts", []) or []):
        where = f"fonts[{i}]"
        role = str(rule.get("role", ""))
        if role not in ROLES:
            raise ProfileError(f"{where}: unknown role {role!r}")
        pattern = _compile(rule.get("match"), where)
        if pattern is None:
            raise ProfileError(f"{where}: 'match' is required")
        p.font_rules.append(
            FontRule(
                pattern=pattern,
                role=role,
                min_size=rule.get("min_size"),
                max_size=rule.get("max_size"),
            )
        )

    captions = raw.get("captions", {}) or {}
    p.figure_re = _compile(captions.get("figure"), "captions.figure")
    p.listing_re = _compile(captions.get("listing"), "captions.listing")
    p.table_re = _compile(captions.get("table"), "captions.table")
    p.caption_max_ratio = float(captions.get("max_size_ratio", 0.95))
    p.callout_labels = [str(x) for x in (raw.get("callout_labels") or [])]

    rh = raw.get("running_head", {}) or {}
    p.running_head_top = float(rh.get("band_top", 0.0))
    p.running_head_bottom = float(rh.get("band_bottom", 0.0))
    p.running_head_patterns = [
        _compile(x, "running_head.patterns") for x in (rh.get("patterns") or [])
    ]
    p.page_number_re = _compile(rh.get("page_number"), "running_head.page_number")

    images = raw.get("images", {}) or {}
    p.image_min_px = int(images.get("min_px", 20))
    p.dpi = int(images.get("dpi", 300))

    tables = raw.get("tables", {}) or {}
    p.table_strategy = tables.get("strategy", "lines_strict")

    para = raw.get("paragraph", {}) or {}
    p.indent_pt = float(para.get("indent_pt", 6.0))
    p.line_break_factor = float(para.get("line_break_factor", 1.6))

    p.hyphenation = bool(raw.get("hyphenation", True))
    p.hyphen_keep = [str(w).lower() for w in (raw.get("hyphen_keep") or [])]

    opener = raw.get("chapter_opener", {}) or {}
    p.opener_min_size = float(opener.get("min_size", 0.0))
    p.opener_skip_art = bool(opener.get("skip_art", False))

    sb = raw.get("sidebars", {}) or {}
    p.sidebar_continued_label = str(sb.get("continued_label", "(continued)"))
    p.sidebar_min_width = float(sb.get("min_width", 200.0))
    p.sidebar_min_height = float(sb.get("min_height", 40.0))

    lc = raw.get("listing_comments", {}) or {}
    p.listing_comment = str(lc.get("marker", "//"))
    p.listing_comment_width = int(lc.get("width", 60))

    p.generated_contents = [
        _compile(x, "generated_contents") for x in (raw.get("generated_contents") or [])
    ]
    p.cover = bool(raw.get("cover", True))
    p.links = bool(raw.get("links", True))
    p.notes = bool(raw.get("notes", True))

    meta = raw.get("metadata", {}) or {}
    p.title = meta.get("title")
    p.author = meta.get("author")
    return p
