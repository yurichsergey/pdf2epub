"""Give every text line a role: body, h1-h3, code, caption, figure_text or ignore.

Font rules from the profile win. When no rule matches and the profile's
fallback is ``auto``, the role comes from font statistics: monospace means
code, and size relative to the document's body size means a heading.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Iterable, Optional, Tuple

from .model import Line, Span
from .profile import Profile

ROLE_PRIORITY = ["body", "code", "h1", "h2", "h3", "caption", "figure_text", "ignore"]


def body_size(lines: Iterable[Line]) -> float:
    """Most common font size, weighted by characters. This is the body text size."""
    weight: Counter = Counter()
    for line in lines:
        for span in line.spans:
            n = len(span.text.strip())
            if n:
                weight[span.size] += n
    if not weight:
        return 10.0
    return weight.most_common(1)[0][0]


class Classifier:
    def __init__(self, profile: Profile, body: float) -> None:
        self.profile = profile
        self.body = body
        self.unmatched_fonts: Counter = Counter()

    def span_role(self, span: Span) -> str:
        for rule in self.profile.font_rules:
            if rule.matches(span.font, span.size):
                return rule.role
        if self.profile.fallback == "body":
            return "body"
        self.unmatched_fonts[f"{span.font} {span.size}"] += len(span.text)
        if span.mono:
            return "code"
        if span.size >= self.body * 1.25:
            return "h1"
        if span.size >= self.body * 1.1:
            return "h2"
        return "body"

    def caption_kind(self, text: str, first_size: float) -> Optional[str]:
        """Return 'figure', 'listing' or 'table' when the line is a caption.

        Captions are set smaller than body text in most books. A sentence that
        starts with "Figure 3.2 shows ..." is set at body size, so it is not a caption.
        """
        if first_size > self.body * self.profile.caption_max_ratio:
            return None
        p = self.profile
        for kind, rx in (("figure", p.figure_re), ("listing", p.listing_re), ("table", p.table_re)):
            if rx is not None and rx.search(text.strip()):
                return kind
        return None

    def line_role(self, line: Line) -> Tuple[str, Optional[str]]:
        """Return (role, caption_kind) for a whole line."""
        weights: Counter = Counter()
        for span in line.spans:
            n = len(span.text.strip())
            if n:
                weights[self.span_role(span)] += n
        if not weights:
            return "ignore", None
        role = max(weights, key=lambda r: (weights[r], -ROLE_PRIORITY.index(r)))
        if role == "code" and any(
            not s.mono and s.text.strip() and self.span_role(s) in ("body", "h1", "h2", "h3")
            for s in line.spans
        ):
            # Prose with inline code (for example "... calls runtime.Gosched().") is body
            # text. A listing line is monospace all the way through.
            role = "body"
        first = next((s for s in line.spans if s.text.strip()), line.spans[0])
        kind = None
        if role not in ("code", "ignore", "figure_text", "h1", "h2", "h3"):
            kind = self.caption_kind(line.text, first.size)
            if kind:
                role = "caption"
        return role, kind

    def is_callout_label(self, text: str) -> bool:
        stripped = text.strip()
        return any(
            stripped == lbl or stripped.startswith(lbl + " ") for lbl in self.profile.callout_labels
        )


def unmatched_report(classifier: Classifier, limit: int = 20):
    return classifier.unmatched_fonts.most_common(limit)


_WS = re.compile(r"\s+")


def normalise_text(text: str) -> str:
    return _WS.sub(" ", text).strip()
