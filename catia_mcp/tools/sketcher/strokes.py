"""Polyline stroke drawing & text-stroke lookup mixin for SketcherTools."""
from __future__ import annotations

from typing import Any

from catia_mcp.results import ArgumentRejected, success_result


class SketcherStrokesMixin:
    """Provides ``_text_strokes_in`` and ``_draw_strokes`` for ``SketcherTools``."""

    def _text_strokes_in(self, sketch_name: str | None
                          ) -> tuple[int, int, int, bool]:
        """How much of this sketch came from ``catia_text_strokes``.

        Returns ``(elements, strokes, total, outline)``: recorded line segments
        that came from text, how many separate strokes they make up, how many
        non-point elements the sketch holds in all. ``elements == total`` means
        the sketch is nothing BUT lettering - which is the one case that can be
        called an engraving sketch without being told.

        Points are excluded from ``total`` on purpose: a construction point adds
        nothing to the outline, so a sketch of glyphs plus a helper point is
        still a sketch of glyphs.
        """
        drawn = (self._drawn.get(self._sketch_key(sketch_name), [])
                 if sketch_name else [])
        body = [item for item in drawn if item.get("kind") != "point"]
        text = [item for item in body
                if item.get("source") in ("text", "text-outline")]
        strokes = len({item.get("stroke") for item in text})
        # WHICH FACE WROTE IT decides whether the lettering is an open stroke
        # (Hershey, "text") or a closed contour (a real font's outline,
        # "text-outline"). The distinction is not cosmetic: a closed contour is
        # pad-able and cannot be engraved by a point-on-curve sweep, so calling
        # it "lettering, therefore a profile is wrong" would be the wrong advice.
        outline = bool(text) and all(item.get("source") == "text-outline"
                                     for item in text)
        return len(text), strokes, len(body), outline

    def _draw_strokes(self, strokes: list[list[list[float]]],
                      construction: bool = False,
                      source: str | None = None) -> str:
        """Draw many polylines as straight segments, in one call.

        ``source`` labels WHO asked for the polylines. It is "text" when
        ``catia_text_strokes`` calls this, and that label is the whole of
        0.3.116's answer to the 2026-11-12 report's P2-5: a sketch full of
        glyphs was being reported with the same "the profile is not closed"
        wording as a solid outline, because the close-time check sees only
        "26 lines, 16 loose ends" and cannot tell a letter from a broken
        contour. The record CAN tell - it knows these lines were drawn as
        font strokes - so the reply stops guessing and says so.

        WHY THIS EXISTS: a glyph outline is 8-20 segments and the one-element
        tools force one call per segment, so a letter was dozens of calls of
        hand-computed control points (2026-11-10 report, §3.1). The report asked
        for a text tool; a text tool needs a font, and a hand-written font would
        be a guess dressed as a feature - this is the part that is certain: the
        whole outline arrives as data and goes into the sketch unchanged.

        STRAIGHT segments, not a spline: catia_sketch_spline through the same
        points interpolates and rounds every corner, which is exactly how their
        hand-built "A" turned into an omega. A stroke that repeats its first
        point comes out closed.

        Degenerate segments are refused BEFORE drawing anything, so a bad point
        list cannot leave half a letter in the sketch.
        """
        self._ensure_sketch_open()
        if not strokes:
            raise ArgumentRejected(
                "catia_sketch_strokes needs at least one stroke, e.g. "
                "[[[0,0],[10,0],[10,10]]].",
                code="BAD_ARGUMENT", stage="validate",
            )
        cleaned: list[list[tuple[float, float]]] = []
        for index, stroke in enumerate(strokes, start=1):
            if not isinstance(stroke, (list, tuple)) or len(stroke) < 2:
                raise ArgumentRejected(
                    f"Stroke {index} has {len(stroke) if hasattr(stroke, '__len__') else '?'} "
                    "point(s); a polyline needs at least 2. Nothing was drawn.",
                    code="BAD_ARGUMENT", stage="validate",
                )
            points: list[tuple[float, float]] = []
            for point in stroke:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    raise ArgumentRejected(
                        f"Stroke {index} has a point that is not an [x, y] pair: "
                        f"{point!r}. Nothing was drawn.",
                        code="BAD_ARGUMENT", stage="validate",
                    )
                points.append((float(point[0]), float(point[1])))
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                if abs(x2 - x1) < 1e-9 and abs(y2 - y1) < 1e-9:
                    raise ArgumentRejected(
                        f"Stroke {index} repeats the point ({x1:g}, {y1:g}) on "
                        "consecutive entries, which draws a zero-length line - "
                        "CATIA accepts it and the profile then fails three steps "
                        "later. Nothing was drawn; remove the duplicate.",
                        code="DEGENERATE_SEGMENT", stage="validate",
                    )
            cleaned.append(points)

        factory = self._active_factory
        segments = 0
        for number, points in enumerate(cleaned, start=1):
            extra = {"source": source, "stroke": number} if source else {}
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                line = factory.CreateLine(x1, y1, x2, y2)
                if construction:
                    try:
                        line.Construction = True
                    except Exception:  # noqa: BLE001 - the line is still drawn
                        pass
                else:
                    # Recorded per SEGMENT, as a "line": that is the kind the
                    # replay path (catia_sketch_copy) and the outline echo already
                    # understand, so a batch-drawn glyph is copyable and its span
                    # bookkeeping stays exact. A new record kind here would have
                    # been an unhandled branch three functions away.
                    self._note_ends((x1, y1), (x2, y2))
                    self._note_element("line", x1=x1, y1=y1, x2=x2, y2=y2,
                                       **extra)
                segments += 1

        xs = [x for points in cleaned for x, _ in points]
        ys = [y for points in cleaned for _, y in points]
        closed = sum(1 for points in cleaned if points[0] == points[-1])
        msg = (
            f"{len(cleaned)} stroke(s) drawn as {segments} straight line(s)"
            + (" as construction geometry" if construction else "")
            + f", covering X {min(xs):g}..{max(xs):g} and Y {min(ys):g}..{max(ys):g} mm"
            + (f"; {closed} of them closed" if closed else "")
            + ". A stroke that repeats its first point is closed; nothing was "
            "smoothed, so corners stay corners."
        )
        return success_result(
            "catia_sketch_strokes",
            msg,
            data={"strokes": len(cleaned), "segments": segments, "closed": closed, "construction": bool(construction)},
            modified=True,
        )
