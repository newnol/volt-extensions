"""Geometry and XML validity regression tests for volt-extensions SVG assets."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
SVG_NS = "{http://www.w3.org/2000/svg}"


def _estimate_span(elem: ET.Element) -> tuple[float, float]:
    text = "".join(elem.itertext()).strip()
    size = float(elem.attrib.get("font-size", "12"))
    spacing = float(elem.attrib.get("letter-spacing", "0"))
    width = len(text) * (0.65 * size + spacing)
    x = float(elem.attrib["x"])
    anchor = elem.attrib.get("text-anchor", "start")
    if anchor == "middle":
        return (x - width / 2.0, x + width / 2.0)
    if anchor == "end":
        return (x - width, x)
    return (x, x + width)


def test_svg_banners_valid_and_no_overflow():
    svgs = sorted(ASSETS_DIR.glob("*.svg"))
    assert len(svgs) == 2

    for path in svgs:
        root = ET.parse(path).getroot()
        _, _, vb_w, vb_h = (float(v) for v in root.attrib["viewBox"].split())
        assert vb_w > 0 and vb_h > 0
        rects = [
            (
                float(r.attrib.get("x", 0)),
                float(r.attrib.get("y", 0)),
                float(r.attrib["width"]),
                float(r.attrib["height"]),
            )
            for r in root.iter(f"{SVG_NS}rect")
            if "width" in r.attrib and "height" in r.attrib
        ]
        for text_el in root.iter(f"{SVG_NS}text"):
            x0, x1 = _estimate_span(text_el)
            y = float(text_el.attrib["y"])
            assert 0 <= x0 and x1 <= vb_w
            for rx, ry, rw, rh in rects:
                if rw < vb_w * 0.6 and rx <= (x0 + x1) / 2 <= rx + rw and ry <= y <= ry + rh:
                    assert x0 >= rx + 6.0 and x1 <= rx + rw - 6.0, f"{path.name}: overflow on '{text_el.text}'"
            if float(text_el.attrib["x"]) < 900:
                assert x1 <= 964.0, f"{path.name}: overlaps right panel: '{text_el.text}'"
