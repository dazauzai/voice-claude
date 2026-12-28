"""Where on a slide nothing stands: how far its words, tables and pictures reach, and what its layout brings along, and the best place between them for a chart. How large words are is worked out
from the sizes in the file, and rather a little too large. All in inches; a box is (left, top, right, bottom)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterator
from xml.etree import ElementTree as ET

from .office import _get, _kid, _kids, _name

Box = tuple[float, float, float, float]
INCH = 914400
LEAST = 0.27, 0.28  # of the slide: a chart that is smaller says nothing
_FOOT = ("dt", "ftr", "sldNum")
_HEX = re.compile(r"[0-9a-fA-F]{6}")
_FILLS = ("solidFill", "gradFill", "blipFill", "pattFill", "grpFill")


def _int(e: ET.Element | None, name: str, other: float) -> float:
    try:
        return float(_get(e, name, "")) if e is not None and _get(e, name, "") else other
    except ValueError:
        return other


def _em(text: str) -> float:
    from .office_slides import _em as em  # it is made of the same letters there
    return em(text)


def words(e: ET.Element) -> str:
    return "".join(t.text or "" for t in e.iter() if _name(t) == "t").strip()


def shapes(tree: ET.Element | None) -> Iterator[ET.Element]:
    """What stands on a slide, from the back to the front; of one that is there twice, for old programs too, only the first."""
    for e in tree if tree is not None else ():
        n = _name(e)
        if n in ("sp", "pic", "graphicFrame", "grpSp", "cxnSp", "contentPart"):
            yield e
        elif n == "AlternateContent":
            yield from shapes(_kid(e, "Choice"))


def _about(e: ET.Element) -> ET.Element | None:
    """Its name, its number, what kind of holder it is."""
    return next((k for k in e if _name(k).startswith("nv")), None)


def holder(e: ET.Element) -> ET.Element | None:
    return _kid(_about(e), "nvPr", "ph")


def kind(ph: ET.Element | None) -> str:
    return "" if ph is None else _get(ph, "type", "obj") or "obj"


@dataclass
class Page:
    """A slide with its layout and its master: their roots."""
    slide: ET.Element
    layout: ET.Element | None
    master: ET.Element | None
    wide: float
    high: float
    more: list[Box] = field(default_factory=list)  # charts that have been put there meanwhile
    without: set[int] = field(default_factory=set)  # id() of holders that are used up
    over: bool = False  # a picture in the middle of the layout is ground too: there is no room beside it

    def __post_init__(self) -> None:
        tree = lambda root: _kid(root, "cSld", "spTree")
        self.its = [e for e in shapes(tree(self.slide)) if _get(_kid(_about(e), "cNvPr"), "hidden") not in ("1", "true")]
        self.under = [*shapes(tree(self.layout))], [*shapes(tree(self.master))]

    # ---------- what a holder takes from the layout and the master ----------

    def models(self, e: ET.Element) -> list[ET.Element]:
        """The shape, and the holders that say what it does not say itself."""
        out, ph = [e], holder(e)
        if ph is None:
            return out
        for level, some in enumerate(self.under):
            if any(e is x for x in some):
                out, ph = [e], holder(e)
                continue
            what, n = kind(ph), _get(ph, "idx", "")
            its = [x for x in some if holder(x) is not None]
            same = lambda x, k: kind(holder(x)) == k or {kind(holder(x)), k} <= {"title", "ctrTitle"}
            found = next((x for x in its if n and _get(holder(x), "idx", "") == n and what not in _FOOT), None) if level == 0 else None
            found = found if found is not None else next((x for x in its if same(x, what)), None)
            if found is None and level == 1 and what not in ("title", "ctrTitle", *_FOOT):
                found = next((x for x in its if kind(holder(x)) == "body"), None)
            if found is not None:
                out.append(found)
                ph = holder(found)
        return out

    def box(self, e: ET.Element) -> Box | None:
        """Where it stands; turned ones with all that they reach over."""
        for x in self.models(e):
            f = next((k for k in x.iter() if _name(k) == "xfrm"), None) if _name(x) == "contentPart" else _kid(x, "xfrm") if _name(x) == "graphicFrame" else _kid(x, "grpSpPr", "xfrm") if _name(x) == "grpSp" else _kid(x, "spPr", "xfrm")
            off, ext = _kid(f, "off"), _kid(f, "ext")
            if off is None or ext is None:
                continue
            x0, y0, w, h = (v / INCH for v in (_int(off, "x", 0), _int(off, "y", 0), _int(ext, "cx", 0), _int(ext, "cy", 0)))
            if turned := math.radians(_int(f, "rot", 0) / 60000):
                a, b = abs(math.cos(turned)), abs(math.sin(turned))
                cx, cy, w, h = x0 + w / 2, y0 + h / 2, w * a + h * b, w * b + h * a
                x0, y0 = cx - w / 2, cy - h / 2
            return x0, y0, x0 + w, y0 + h
        return None

    def seen(self, e: ET.Element) -> bool:
        """Has it a colour or an edge of its own, apart from its words?"""
        if _name(e) != "sp":
            return True
        for x in self.models(e):
            its, style = _kid(x, "spPr"), _kid(x, "style")
            said = [_name(k) for k in its] if its is not None else []
            edge = [_name(k) for k in _kid(its, "ln")] if _kid(its, "ln") is not None else []
            if any(n in _FILLS for n in (*said, *edge)) or "noFill" not in edge and _int(_kid(style, "lnRef"), "idx", 0):  # (its style may draw the edge)
                return True
            if "noFill" in said:
                return False
            if _int(_kid(style, "fillRef"), "idx", 0):
                return True
        return False

    def _said(self, e: ET.Element, level: int, *path: str) -> Iterator[ET.Element]:
        """What is said of paragraphs of this level, from the nearest to the farthest."""
        its, lvl = self.models(e), f"lvl{level + 1}pPr"
        what = kind(holder(e))
        styles = "titleStyle" if what in ("title", "ctrTitle") else "bodyStyle" if what and what not in _FOOT else "otherStyle"
        for x in (*(_kid(x, "txBody", "lstStyle", lvl) for x in its), _kid(self.master, "txStyles", styles, lvl)):
            if (found := _kid(x, *path) if path else x) is not None:
                yield found

    def reach(self, e: ET.Element) -> Box | None:
        """How far what is seen of it goes. None: nothing is."""
        at = self.box(e)
        if at is None:
            return None
        if _name(e) == "graphicFrame" and (table := next((t for t in e.iter() if _name(t) == "tbl"), None)) is not None:
            return self._table(table, at)
        shown, body = self.seen(e), _kid(e, "txBody")
        if body is None or not words(body):
            return at if shown else None
        props = [b for x in self.models(e) if (b := _kid(x, "txBody", "bodyPr")) is not None]
        said = lambda name, other: next((_get(b, name) for b in props if _get(b, name)), other)
        if said("vert", "horz") != "horz" or float(said("numCol", "1")) > 1 or (_get(_kid(_kid(e, "spPr"), "xfrm"), "rot", "0") or "0") != "0":
            return at
        if any(_get(k, "prst") != "textNoShape" for b in props for k in _kids(b, "prstTxWarp")):  # letters as large as their box
            return at
        inch = lambda name, other: float(said(name, other)) / INCH
        left, right, top, bottom = inch("lIns", 91440), inch("rIns", 91440), inch("tIns", 45720), inch("bIns", 45720)
        fits = next((f for b in props if (f := next((k for k in b if _name(k) in ("normAutofit", "spAutoFit", "noAutofit")), None)) is not None), None)
        shrunk, closer = _int(fits, "fontScale", 100_000) / 1e5, _int(fits, "lnSpcReduction", 0) / 1e5
        room = max(0.2, at[2] - at[0] - left - right)
        down, spans = 0.0, []
        for p in _kids(body, "p"):
            level = int(_int(_kid(p, "pPr"), "lvl", 0))
            own = lambda *path: next((x for x in (_kid(p, "pPr", *path), *self._said(e, level, *path)) if x is not None), None)
            sizes = [_int(r, "sz", 0) for r in p.iter() if _name(r) in ("rPr", "endParaRPr") and _int(r, "sz", 0)]
            size = (max(sizes) if sizes else next((s for x in self._said(e, level, "defRPr") if (s := _int(x, "sz", 0))), 1800)) / 100 * shrunk
            edge = next((_int(x, "marL", 0) for x in (_kid(p, "pPr"), *self._said(e, level)) if x is not None and _get(x, "marL", "")), 0) / INCH
            lines = "".join("\n" if _name(r) == "br" else t.text or "" for r in p for t in ([r] if _name(r) == "br" else _kids(r, "t"))).split("\n")
            across = [self._across(x, size, own("tabLst")) for x in lines]
            rows = len(lines) if said("wrap", "square") == "none" else sum(max(1, math.ceil(x / max(0.2, room - edge))) for x in across)
            high = own("lnSpc", "spcPct")
            gap = lambda name, other: other if (x := own(name)) is None else _int(_kid(x, "spcPts"), "val", 0) / 100 if _kid(x, "spcPts") is not None else _int(_kid(x, "spcPct"), "val", 0) / 1e5 * size * 1.2
            each = size * 1.25 * (_int(high, "val", 100_000) / 1e5 - closer) if own("lnSpc", "spcPts") is None else _int(own("lnSpc", "spcPts"), "val", 0) / 100
            down += (rows * each + gap("spcBef", size * 0.2) + gap("spcAft", 0)) / 72
            if words(p):
                much = min(max(across) + edge, room) if said("wrap", "square") != "none" else max(across) + edge
                how = next((_get(x, "algn") for x in (_kid(p, "pPr"), *self._said(e, level)) if x is not None and _get(x, "algn", "")), "l")
                x0 = at[0] + left + ((room - much) / 2 if how == "ctr" else room - much if how == "r" else 0)
                spans.append((x0, x0 + much))
        if fits is not None and _name(fits) == "normAutofit" and shrunk == 1:
            down = min(down, at[3] - at[1] - top - bottom)  # it is made to fit
        anchor = said("anchor", "t")
        y = at[1] + top if anchor == "t" else at[3] - bottom - down if anchor == "b" else (at[1] + at[3] - down) / 2
        x0, y0, x1, y1 = min(a for a, _ in spans), y, max(b for _, b in spans), y + down
        if said("anchorCtr", "0") in ("1", "true"):  # all of it in the middle
            x0, x1 = ((at[0] + left + at[2] - right + d * (x1 - x0)) / 2 for d in (-1, 1))
        if any(_name(x) in ("oMath", "oMathPara") for x in body.iter()):  # nobody knows how large a formula is
            x0, y0, x1, y1 = min(x0, at[0]), min(y0, at[1]), max(x1, at[2]), max(y1, at[3])
        elif fits is not None and _name(fits) == "spAutoFit":  # the box is as high as its words
            y0, y1 = min(y0, at[1]), max(y1, at[3])
        if shown:  # the box, and the words where they run out of it (they are worked out a little too large)
            fitted = fits is not None and _name(fits) == "normAutofit"
            return tuple(a if fitted or abs(a - b) < 0.15 or (a < b) == (i < 2) else b for i, (a, b) in enumerate(zip(at, (x0, y0, x1, y1))))
        return x0, y0, x1, y1

    def _across(self, line: str, size: float, stops: ET.Element | None) -> float:
        """How wide a line is, with its tabs."""
        own, x = sorted(_int(k, "pos", 0) / INCH for k in _kids(stops, "tab")), 0.0
        for k, piece in enumerate(line.split("\t")):
            if k:
                x = next((s for s in own if s > x), math.floor(x + 1.0001))
            x += _em(piece) * size * 1.05 / 72
        return x

    def _table(self, table: ET.Element, at: Box) -> Box:
        """A row is as high as its words need, whatever the file says."""
        cols = [_int(g, "w", 0) / INCH for g in _kids(_kid(table, "tblGrid"), "gridCol")]
        high = 0.0
        for tr in _kids(table, "tr"):
            most = _int(tr, "h", 0) / INCH
            for i, tc in enumerate(_kids(tr, "tc")):
                span = int(_int(tc, "gridSpan", 1))
                room, need = max(0.2, sum(cols[i:i + span]) - 0.2), 0.0
                for p in _kids(_kid(tc, "txBody"), "p"):
                    size = max([_int(r, "sz", 0) for r in p.iter() if _name(r) in ("rPr", "endParaRPr")] or [0]) / 100 or 18
                    need += max(1, math.ceil(_em(words(p)) * size * 1.05 / 72 / room)) * size * 1.22 / 72
                if _int(tc, "rowSpan", 1) == 1 and need:
                    most = max(most, need + 0.1)
            high += most
        return at[0], at[1], at[0] + (sum(cols) or at[2] - at[0]), at[1] + max(high, 0.2)

    # ---------- what is taken ----------

    def title(self) -> ET.Element | None:
        return next((e for e in self.its if kind(holder(e)) in ("title", "ctrTitle")), None)

    def _part(self, b: Box) -> float:
        """How much of the slide it covers."""
        return max(0.0, min(b[2], self.wide) - max(b[0], 0)) * max(0.0, min(b[3], self.high) - max(b[1], 0)) / (self.wide * self.high)

    def spread(self, e: ET.Element) -> Iterator[tuple[ET.Element, Box]]:
        """The shape and how far it goes; of a group each of its members."""
        f = _kid(e, "grpSpPr", "xfrm") if _name(e) == "grpSp" else None
        ext, inner, off, to = (_kid(f, k) for k in ("ext", "chExt", "off", "chOff"))
        if f is None or None in (ext, inner, off, to) or _int(f, "rot", 0) or not _int(inner, "cx", 0) or not _int(inner, "cy", 0):
            if (b := self.reach(e)) is not None:
                yield e, b
            return
        across, down = (_int(ext, k, 0) / _int(inner, k, 1) for k in ("cx", "cy"))
        for k in shapes(e):
            if _get(_kid(_about(k), "cNvPr"), "hidden") in ("1", "true"):
                continue
            for x, b in self.spread(k) if abs(across - 1) < 0.02 and abs(down - 1) < 0.02 or _name(k) == "grpSp" else [(k, c)] if (self.seen(k) or words(k)) and (c := self.box(k)) is not None else []:
                yield x, tuple((v - _int(to, "xy"[i % 2], 0) / INCH) * (across, down)[i % 2] + _int(off, "xy"[i % 2], 0) / INCH for i, v in enumerate(b))

    def decor(self) -> Iterator[tuple[ET.Element, Box]]:
        """What the layout and the master bring along, and show on this slide."""
        shown = _get(self.slide, "showMasterSp") not in ("0", "false")
        for level, some in enumerate(self.under):
            for e in some if shown and (level == 0 or _get(self.layout, "showMasterSp") not in ("0", "false")) else ():
                if holder(e) is None:
                    b = self.box(e) if _name(e) == "grpSp" else None
                    yield from [(e, b)] if b is not None and self._mark(e, b) else self.spread(e)  # an emblem that is drawn

    def _panel(self, e: ET.Element, b: Box) -> list[Box]:
        """The edges of an empty card: there is room on it, but nothing is to lie across them."""
        shape, fill = _get(_kid(e, "spPr", "prstGeom"), "prst", ""), _kid(e, "spPr", "solidFill")
        if _name(e) != "sp" or words(e) or shape not in ("rect", "roundRect") or b[2] - b[0] < LEAST[0] * self.wide or b[3] - b[1] < LEAST[1] * self.high:
            return []
        bare = _kid(e, "spPr", "noFill") is not None or fill is None and not _int(_kid(e, "style", "fillRef"), "idx", 0) and not any(_kid(e, "spPr", k) is not None for k in _FILLS)
        x0, y0, x1, y1 = b
        return [(x0, y0, x0, y1), (x1, y0, x1, y1), (x0, y0, x1, y0), (x0, y1, x1, y1)] if bare or fill is not None and self.pale(fill) else []

    def _mark(self, e: ET.Element, b: Box) -> bool:
        """Ground: in the middle of what comes with every slide, and all else stands on it. Words across the slide, a picture that is washed out, whatever the holder for the contents lies on there
        (a pale emblem)."""
        x, y = (b[0] + b[2]) / 2 / self.wide, (b[1] + b[3]) / 2 / self.high
        if not (0.25 < x < 0.75 and 0.28 < y < 0.78 and b[2] - b[0] > 0.15 * self.wide and b[3] - b[1] > 0.1 * self.high and self._part(b) < 0.8):
            return False
        if _name(e) == "sp" and (not words(e) or self.seen(e)):
            return False
        if _int(_kid(e, "spPr", "xfrm"), "rot", 0) % 5_400_000 if _name(e) == "sp" else any(_name(k) == "lum" and _int(k, "bright", 0) >= 40_000 or _name(k) == "alphaModFix" and _int(k, "amt", 1e5) < 60_000 for k in e.iter()):
            return True
        return 0.35 < x < 0.65 and self._part(b) < 0.5 and self._beneath(e, b)

    def _beneath(self, e: ET.Element, b: Box) -> bool:
        """Does the holder for the contents lie on it, in the same layout or master?"""
        some = next((some for some in self.under if any(e is x for x in some)), [])
        return any(kind(holder(h)) in ("obj", "body") and (c := self.box(h)) is not None and all(min(b[i + 2], c[i + 2]) - max(b[i], c[i]) > 0.7 * (b[i + 2] - b[i]) for i in (0, 1)) for h in some)

    def taken(self) -> tuple[list[Box], Box, bool]:
        """(what must not be covered, the part of the slide that there is for a chart at all, is there a picture behind all of it?)"""
        W, H = self.wide, self.high
        out, top, bottom, behind, left, right = [*self.more], 0.04 * H, 0.96 * H, False, 0.04 * W, 0.96 * W
        all_of = [x for e in self.its for x in self.spread(e)]
        if any(self.box(e) is None and (_name(e) != "sp" or words(e)) for e in self.its):  # nobody knows where it is
            out.append((0, 0, W, H))
        for i, (e, b) in enumerate(all_of):
            if self._part(b) > 0.8 and _name(e) in ("sp", "pic") and not words(e) and any(words(x) and self._part(c) and c[0] < b[2] and c[2] > b[0] for x, c in all_of[i + 1:]):
                behind = True
            elif kind(holder(e)) not in ("title", "ctrTitle"):
                out += self._panel(e, b) or [b]
        if (t := self.title()) is not None and (at := self.box(t)) is not None:
            its = self.reach(t) or at
            if at[2] - at[0] >= 0.5 * W and its[1] < 0.4 * H:  # nothing beside a title, and nothing above it
                top = max(top, max(its[3], min(at[3], 0.25 * H)) + 0.012 * W)
                left, right = max(left, min(at[0], 0.1 * W)), min(right, max(at[2], 0.9 * W))  # as far to the sides as the title
            else:
                out.append((min(at[0], its[0]), min(at[1], its[1]), max(at[2], its[2]), max(at[3], its[3])))
        for e, b in self.decor():
            plain = _name(e) == "sp" and not words(e)
            if self._mark(e, b):
                continue
            if self.over and _name(e) == "pic" and 0.35 < (b[0] + b[2]) / 2 / W < 0.65 and self._part(b) < 0.5:
                behind = True
                continue
            if self._part(b) < (0.5 if plain else 0.8):
                out += self._panel(e, b) or [b]
            else:
                behind = behind or not self.pale(_kid(e, "spPr", "solidFill"))
        feet = [b[1] for some in (self.its, *self.under[:1]) for e in some if kind(holder(e)) in _FOOT and (b := self.box(e)) is not None]
        if feet and min(feet) > 0.8 * H:
            bottom = min(bottom, *feet)
        return out, (left, top, right, bottom), behind

    def empty(self, side: str = "") -> tuple[ET.Element, Box] | None:
        """A holder for a chart that nobody has used, large enough, and with nothing on it; and where in it the chart goes: on the side that is asked for."""
        out, room, _ = self.taken()
        found: list[tuple[ET.Element, Box]] = []
        for e in self.its:
            if _name(e) == "sp" and kind(holder(e)) in ("obj", "chart") and id(e) not in self.without and not words(e) and (b := self.box(e)) is not None and not self.seen(e):
                if b[2] - b[0] >= LEAST[0] * self.wide and b[3] - b[1] >= LEAST[1] * self.high and self._part(b) and b[0] >= 0 and b[1] >= 0 and b[2] <= self.wide and b[3] <= self.high:
                    if not any(min(b[2], c[2]) - max(b[0], c[0]) > 0.05 and min(b[3], c[3]) - max(b[1], c[1]) > 0.05 for c in out):
                        found.append((e, b))
        if side in ("", "顶"):
            return found[0] if found else None
        gap = 0.006 * self.wide
        half = lambda b: {"右": ((b[0] + b[2]) / 2 + gap, b[1], b[2], b[3]), "左": (b[0], b[1], (b[0] + b[2]) / 2 - gap, b[3]), "下": (b[0], (b[1] + b[3]) / 2 + gap, b[2], b[3]), "上": (b[0], b[1], b[2], (b[1] + b[3]) / 2 - gap)}[side]
        return next(((e, b) for some in (found, [(e, half(b)) for e, b in found]) for e, b in some if self.on(b, side) and b[2] - b[0] >= LEAST[0] * self.wide and b[3] - b[1] >= LEAST[1] * self.high), None)

    def on(self, b: Box, side: str) -> bool:
        """Is it on this side of what there is for a chart: 右 左 下 上?"""
        _, (_, y0, _, y1), _ = self.taken()
        return self._on(b, side, y0, y1)

    def _on(self, b: Box, side: str, y0: float, y1: float) -> bool:
        x, y, W = (b[0] + b[2]) / 2, ((b[1] + b[3]) / 2 - y0) / (y1 - y0), self.wide
        return {"右": x > 0.55 * W and b[0] > 0.24 * W, "左": x < 0.45 * W and b[2] < 0.76 * W, "下": y > 0.55 and b[1] > y0 + 0.2 * (y1 - y0), "": False}.get(side, y < 0.45 and b[3] < y1 - 0.2 * (y1 - y0))

    def room_for(self, natural: float, side: str = "") -> tuple[ET.Element | None, Box | None]:
        """(the empty holder that is to be filled, where the chart goes). A picture in the middle of the layout is gone round if that can be done, else it is ground."""
        for over in (False, True):
            self.over = over
            held = self.empty(side)
            at = None if held else self.place(natural, side)
            if side and at is not None and not self.on(at, side):  # no room there: then where PowerPoint would put it
                held = self.empty()
            if held or at is not None:
                return held or (None, at)
        return None, None

    def place(self, natural: float, side: str = "") -> Box | None:
        """The best place for a chart. natural: how much wider than high it likes to be; side: 右 左 下 上, where it is to stand if it can."""
        W, H = self.wide, self.high
        out, (x0, y0, x1, y1), _ = self.taken()
        gap, most = 0.012 * W, min(3.2, max(2.2, natural)) if natural > 1.6 else 1.8
        some = [(a - gap, b - gap, c + gap, d + gap) for a, b, c, d in out if c > x0 and a < x1 and d > y0 and b < y1]
        xs = {x0, x1, *(x for a, _, c, _ in some for x in (a, c) if x0 < x < x1)}
        if len(xs) > 60:  # hundreds of small things: from line to line of a grid
            xs = {x0 + (x1 - x0) * i / 48 for i in range(49)}
        middle = [(m - gap / 2, m + gap / 2) for m in ((x0 + x1) / 2, (y0 + y1) / 2)]  # half of it is on the side that is asked for, when nothing else is
        xs = sorted(xs | ({*middle[0]} if side in ("右", "左") else set()))
        best: tuple[float, Box] | None = None
        for i, left in enumerate(xs):
            for right in reversed(xs[i + 1:]):
                if right - left < LEAST[0] * W:
                    break
                there = [(b, d) for a, b, c, d in some if a < right and c > left]
                for cut in ([], [middle[1]]) if side in ("上", "下") else ([],):
                    y = y0
                    for b, d in [*sorted(there + cut), (y1, y1)]:
                        w = min(right - left, (min(b, y1) - y) * most)
                        h = min(min(b, y1) - y, w / 1.15)
                        if h >= LEAST[1] * H and w >= LEAST[0] * W:
                            cx, cy = (left + right) / 2, (y + min(b, y1)) / 2
                            its = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
                            worth = w * h * ((4 if side == "顶" else 100) if self._on(its, side, y0, y1) else 1)
                            if best is None or worth > best[0] * 1.0001:
                                best = worth, its
                        y = max(y, d)
        return best[1] if best else None

    def where(self, b: Box) -> str:
        """In a word: 右边."""
        x, y = (b[0] + b[2]) / 2 / self.wide, (b[1] + b[3]) / 2 / self.high
        return "右边" if x > 0.6 else "左边" if x < 0.4 else "下面" if y > 0.62 and b[1] > 0.35 * self.high else "上面" if y < 0.45 and b[3] < 0.62 * self.high else "中间"

    def pale(self, fill: ET.Element | None) -> bool:
        """Is this plain paper in the colour that the letters are meant for?"""
        colour: Any = fill[0] if fill is not None and len(fill) else None
        if colour is not None and _name(colour) == "schemeClr":
            return _get(colour, "val") in ("bg1", "lt1") and not any(_name(k) in ("lumMod", "shade") and _int(k, "val", 1e5) < 80_000 for k in colour)
        if colour is not None and _name(colour) in ("srgbClr", "sysClr"):
            v = _get(colour, "lastClr") or _get(colour, "val")
            dark = _get(_kid(self.master, "clrMap"), "tx1", "dk1") == "dk1"
            return bool(_HEX.fullmatch(v)) and dark and sum(int(v[i:i + 2], 16) * k for i, k in ((0, 0.3), (2, 0.59), (4, 0.11))) > 215
        return False

    def light(self) -> bool:
        bg = next((b for root in (self.slide, self.layout, self.master) if (b := _kid(root, "cSld", "bg")) is not None), None)
        return bg is None or self.pale(_kid(bg, "bgRef") if _kid(bg, "bgRef") is not None else _kid(bg, "bgPr", "solidFill"))
