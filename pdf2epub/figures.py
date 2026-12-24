"""Find figure regions on a page and attach their captions.

A figure is a group of vector drawings, hairlines and raster images that sit
close together, plus the figure lettering (role ``figure_text``) on them. The
whole group is rendered as one picture. Graphics that enclose body text,
code, captions or table text (callout boxes, listing bars, table cells) are
not figures, so they are left alone.

Lettering that belongs to no graphic stays as text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Set

from .model import Line, RawPage, Rect
from .profile import Profile
from .structure import line_size

TEXT_ROLES = {"body", "h1", "h2", "h3", "code", "caption"}
BODY_ROLES = {"body", "h1", "h2", "h3", "code"}
CLUSTER_PAD = 10.0      # pt; graphics this close together belong to one figure
MIN_UNLABELLED = 40.0   # pt; smaller unlabelled groups without lettering are decoration
TEXT_COVER_SHARE = 0.05  # an unlabelled picture covering this share of a text line is not a picture
MIN_ORNAMENT_W = 60.0  # pt; an unlabelled group narrower than this, with no lettering, is an ornament
MIN_ORNAMENT_H = 40.0  # pt
MAX_CAPTION_GAP = 60.0  # pt between a figure and its caption
MAX_SIDE_CAPTION = 200.0  # pt horizontally between a figure and a side caption
MAX_LEADER = 60.0         # pt; hairlines longer than this are rules, not part of a figure
SHORT_LETTERING = 25      # characters; shorter text inside a picture is its lettering
SHORT_LABEL = 40          # characters; a short line inside a picture is a label of it
MIN_GRAPHICS_FOR_LABELS = 5


@dataclass
class FigureRegion:
    page: int
    rect: Rect
    caption: Optional[Line] = None
    caption_index: Optional[int] = None
    labelled: bool = False
    lettering: List[int] = field(default_factory=list)   # line indices absorbed
    caption_extra: List[int] = field(default_factory=list)  # caption lines that wrap below the first


@dataclass
class FigureResult:
    figures: List[FigureRegion] = field(default_factory=list)
    consumed: Set[int] = field(default_factory=set)   # indices of lines absorbed
    skipped_clusters: int = 0
    skipped_over_text: int = 0
    skipped_ornaments: int = 0
    skipped_beside_code: int = 0


def _cluster(rects: Sequence[Rect], pad: float) -> List[List[int]]:
    parent = list(range(len(rects)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    padded = [r.expand(pad) for r in rects]
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if padded[i].intersects(padded[j]):
                parent[find(i)] = find(j)
    groups: dict = {}
    for i in range(len(rects)):
        groups.setdefault(find(i), []).append(i)
    return [sorted(g) for g in sorted(groups.values(), key=lambda g: g[0])]


def _caption_followers(
    lines: Sequence[Line],
    roles: Sequence[str],
    kinds: Sequence[Optional[str]],
    cap_idx: int,
    taken: Set[int],
) -> List[int]:
    """Caption lines that wrap onto the next line: same left edge, set in the caption's
    size or smaller, directly below. A body paragraph (larger type) is not pulled in."""
    cap = lines[cap_idx]
    size = line_size(cap)
    below = sorted(
        (ln.rect.y0, j)
        for j, (ln, role) in enumerate(zip(lines, roles))
        if j != cap_idx and j not in taken and role == "body" and kinds[j] is None
        and abs(ln.rect.x0 - cap.rect.x0) <= 6 and ln.rect.y0 > cap.rect.y0
    )
    out: List[int] = []
    prev = cap
    for _, j in below:
        ln = lines[j]
        if ln.rect.y0 - prev.rect.y1 > 0.8 * size or line_size(ln) > size + 0.5:
            break
        out.append(j)
        prev = ln
    return out


def _covers_text(rect: Rect, lines: Sequence[Line], roles: Sequence[str]) -> bool:
    """True when the rectangle covers a quarter or more of any text line."""
    for ln, ro in zip(lines, roles):
        if ro not in TEXT_ROLES:
            continue
        area = ln.rect.area
        if area <= 0:
            continue
        ix = min(rect.x1, ln.rect.x1) - max(rect.x0, ln.rect.x0)
        iy = min(rect.y1, ln.rect.y1) - max(rect.y0, ln.rect.y0)
        if ix > 0 and iy > 0 and ix * iy >= TEXT_COVER_SHARE * area:
            return True
    return False


def _beside_code(rect: Rect, lines: Sequence[Line], roles: Sequence[str]) -> bool:
    """True when the rectangle shares a row with a listing line. A picture next to
    code is an annotation (an arrow or bracket with its note): the note becomes a
    comment in the listing, so the picture is not drawn."""
    for ln, ro in zip(lines, roles):
        if ro != "code":
            continue
        if min(rect.y1, ln.rect.y1) - max(rect.y0, ln.rect.y0) > 2.0:
            return True
    return False


def detect_figures(
    raw: RawPage,
    lines: Sequence[Line],
    roles: Sequence[str],
    kinds: Sequence[Optional[str]],
    profile: Profile,
    skip_images: bool = False,
) -> FigureResult:
    result = FigureResult()
    page_area = raw.width * raw.height

    # 1. graphics: drawings (hairlines included, they connect parts of a figure) and images
    graphics: List[Rect] = []
    for r in raw.drawings:
        if r.area > 0.6 * page_area:
            continue  # page backgrounds
        graphics.append(r)
    if not skip_images:
        for im in raw.images:
            if min(im.width_px, im.height_px) < profile.image_min_px:
                continue
            if im.rect.area > 0.6 * page_area:
                continue
            graphics.append(im.rect)

    # 2. drop graphics that enclose body text (callout boxes, listing bars, table cells)
    text_centres = [line.rect.center for line, role in zip(lines, roles) if role in TEXT_ROLES]
    graphics = [g for g in graphics if not any(g.contains_point(x, y) for x, y in text_centres)]
    # captions may sit inside a figure's box; only running text vetoes a figure
    body_centres = [line.rect.center for line, role in zip(lines, roles) if role in BODY_ROLES]

    # 3. lettering joins the graphics it sits on
    lettering_idx = [i for i, role in enumerate(roles) if role == "figure_text"]
    parts: List[Rect] = list(graphics) + [lines[i].rect for i in lettering_idx]
    is_graphic = [True] * len(graphics) + [False] * len(lettering_idx)
    if not graphics:
        return result

    def accept(group: List[int]) -> None:
        gfx = [i for i in group if is_graphic[i]]
        if not gfx:
            return  # lettering on its own is text, not a picture
        rect = parts[group[0]]
        for i in group[1:]:
            rect = rect.union(parts[i])
        absorbed = [lettering_idx[i - len(graphics)] for i in group if not is_graphic[i]]
        inside = [j for j, (line, role) in enumerate(zip(lines, roles))
                  if role in BODY_ROLES and rect.contains_point(*line.rect.center)]
        if inside:
            # Short body-font labels inside a large picture are part of it. Code and
            # longer text are never absorbed: they stay in the flow.
            labels = [j for j in inside
                      if roles[j] == "body" and len(lines[j].text.strip()) <= SHORT_LABEL]
            if len(labels) == len(inside) and len(gfx) >= MIN_GRAPHICS_FOR_LABELS:
                absorbed.extend(labels)
            elif len(group) > 1:
                # A brace or leader stuck to nearby text: try each piece on its own.
                for member in group:
                    accept([member])
                return
            else:
                result.skipped_over_text += 1
                return
        result.figures.append(FigureRegion(page=raw.index, rect=rect, lettering=absorbed))

    for group in _cluster(parts, pad=CLUSTER_PAD):
        accept(group)

    # 4. captions: attach each figure caption to the nearest region
    for cap_idx, (line, kind) in enumerate(zip(lines, kinds)):
        if kind != "figure" or cap_idx in result.consumed:
            continue
        cap = line
        best = None
        best_score = float("inf")
        best_mode = ""
        for fig in result.figures:
            if fig.caption is not None:
                continue
            # horizontal distance: 0 when the caption shares columns with the figure
            if cap.rect.x1 < fig.rect.x0:
                hd = fig.rect.x0 - cap.rect.x1          # caption to the left (side caption)
            elif cap.rect.x0 > fig.rect.x1:
                hd = cap.rect.x0 - fig.rect.x1          # caption to the right (side caption)
            else:
                hd = 0.0
            if hd > MAX_SIDE_CAPTION:
                continue
            if fig.rect.y1 <= cap.rect.y0 + 6:       # caption below the figure
                gap, mode = cap.rect.y0 - fig.rect.y1, "below"
            elif fig.rect.y0 >= cap.rect.y1 - 6:     # caption above the figure
                gap, mode = fig.rect.y0 - cap.rect.y1, "above"
            elif fig.rect.y0 < cap.rect.y0 - 10 and hd == 0.0:
                gap, mode = 0.0, "inside"            # caption sits inside the lower edge of the box
            elif fig.rect.y0 - 10 <= cap.rect.y0 <= fig.rect.y1 + 10:
                gap, mode = 0.0, "side"              # caption beside the figure, same band
            else:
                continue
            if gap > MAX_CAPTION_GAP:
                continue
            score = gap + 0.5 * hd
            if score < best_score:
                best, best_score, best_mode = fig, score, mode
        if best is not None:
            if best_mode == "inside" and best.rect.y0 < cap.rect.y0 - 10:
                best.rect = Rect(best.rect.x0, best.rect.y0, best.rect.x1, cap.rect.y0 - 1)
            best.caption = cap
            best.caption_index = cap_idx
            best.labelled = True
            best.caption_extra = _caption_followers(lines, roles, kinds, cap_idx, result.consumed)
            result.consumed.add(cap_idx)
            result.consumed.update(best.caption_extra)

    # 4b. a picture is often built from many pieces, and only one of them sits next to
    #     the caption. A labelled picture occupies the space between the body text above
    #     it and its caption: unlabelled pieces inside that space belong to it, unless the
    #     joined box would swallow body text.
    body_lines = [ln for ln, ro in zip(lines, roles) if ro in BODY_ROLES]
    for host in [f for f in result.figures if f.labelled]:
        cap = host.caption
        if cap is None:
            continue
        above = [ln.rect.y1 for ln in body_lines
                 if ln.rect.y1 <= min(host.rect.y0, cap.rect.y0) + 2 and ln.rect.x1 >= host.rect.x0 - 20
                 and ln.rect.x0 <= host.rect.x1 + 20]
        zone_top = max(above, default=0.0)
        zone_bottom = cap.rect.y0
        # a picture spans the text column, not only the width of its caption
        if body_lines:
            zone_x0 = min(ln.rect.x0 for ln in body_lines)
            zone_x1 = max(ln.rect.x1 for ln in body_lines)
        else:
            zone_x0 = min(host.rect.x0, cap.rect.x0)
            zone_x1 = max(host.rect.x1, cap.rect.x1)
        for fig in list(result.figures):
            if fig.labelled or fig not in result.figures:
                continue
            cx, cy = fig.rect.center
            if not (zone_top - 2 <= cy <= zone_bottom + 2 and zone_x0 - 20 <= cx <= zone_x1 + 20):
                continue
            joined = host.rect.union(fig.rect)
            if any(joined.contains_point(x, y) for x, y in body_centres):
                continue
            host.rect = joined
            host.lettering.extend(fig.lettering)
            result.figures.remove(fig)

    # 5. keep a region if it is labelled, large, or carries lettering
    kept: List[FigureRegion] = []
    for fig in result.figures:
        big = fig.rect.width >= MIN_UNLABELLED and fig.rect.height >= MIN_UNLABELLED
        ornament = (not fig.labelled and not fig.lettering
                    and (fig.rect.width < MIN_ORNAMENT_W or fig.rect.height < MIN_ORNAMENT_H))
        if not fig.labelled and _beside_code(fig.rect, lines, roles):
            result.skipped_beside_code += 1
            continue
        if not fig.labelled and _covers_text(fig.rect, lines, roles):
            # an unlabelled graphic that sits on running text or code would cut that text
            # in the picture: leave the text as text
            result.skipped_over_text += 1
            continue
        if ornament:
            result.skipped_ornaments += 1   # small, unlabelled, no lettering: a rule or ornament
        elif fig.labelled or big or fig.lettering:
            kept.append(fig)
        else:
            result.skipped_clusters += 1
    result.figures = kept

    # 6. lettering inside a kept region belongs to the picture; the rest stays text
    for fig in result.figures:
        result.consumed.update(fig.lettering)
        # short text that sits inside a picture (axis letters, labels set in a text font)
        # is the picture's lettering, not running text
        for idx, (line, role) in enumerate(zip(lines, roles)):
            if idx in result.consumed or role not in ("body", "figure_text"):
                continue
            if len(line.text.strip()) <= SHORT_LETTERING and fig.rect.contains_point(*line.rect.center):
                result.consumed.add(idx)
                fig.lettering.append(idx)
    return result
