"""Draw the PPTX as a PDF for a quick preview: build/SLIDES-PREVIEW.pdf.

    python3 -B apercu.py [FILE.pptx] [FILE.pdf]

Reads the shapes, texts, tables and pictures of the PPTX file. Covers only what
exporter_diapositives.py makes. PowerPoint can show small differences.
"""

import base64
from html import escape
from pathlib import Path
import sys

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from weasyprint import HTML

HERE = Path(__file__).resolve().parent
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def rgb(node):
    solid = node.find(f"{A}solidFill/{A}srgbClr") if node is not None else None
    return f"#{solid.get('val')}" if solid is not None else None


def text_html(frame, w, h, pad=(0, 0)):
    out = []
    for p in frame.paragraphs:
        if not p.runs:
            continue
        align = {2: "center", 3: "right"}.get(int(p.alignment) if p.alignment else 1, "left")
        size = p.runs[0].font.size.pt
        spacing = p.line_spacing.pt if p.line_spacing else size * 1.2
        spans = "".join(f'<span style="color:#{r.font.color.rgb};font-weight:{700 if r.font.bold else 400}">'
                        f"{escape(r.text)}</span>" for r in p.runs)
        out.append(f'<p style="margin:{p.space_before.pt if p.space_before else 0}pt 0 0;text-align:{align};'
                   f'font:{size}pt/{spacing}pt Arial">{spans}</p>')
    return out and (f'<div style="display:flex;flex-direction:column;justify-content:'
                    f'{"center" if frame.vertical_anchor and int(frame.vertical_anchor) == 3 else "flex-start"};'
                    f'width:{w - 2 * pad[0]}pt;height:{h - 2 * pad[1]}pt;padding:{pad[1]}pt {pad[0]}pt">'
                    f'{"".join(out)}</div>') or ""


def shape_html(s):
    x, y, w, h = (v.pt for v in (s.left, s.top, s.width, s.height))
    style = f"position:absolute;left:{x}pt;top:{y}pt;width:{w}pt;height:{h}pt;"
    if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
        data = base64.b64encode(s.image.blob).decode()
        return f'<img style="{style}outline:1pt solid #C9CFBC" src="data:{s.image.content_type};base64,{data}">'
    if s.has_table if hasattr(s, "has_table") else False:
        out, top = [], y
        for row in s.table.rows:
            left = x
            for cell, column in zip(row.cells, s.table.columns):
                cw, rh = column.width.pt, row.height.pt
                out.append(f'<div style="position:absolute;left:{left}pt;top:{top}pt;width:{cw}pt;height:{rh}pt;'
                           f'background:#{cell.fill.fore_color.rgb}">'
                           + text_html_cell(cell, cw, rh) + "</div>")
                left += cw
            top += row.height.pt
        return "".join(out)
    if s.shape_type == MSO_SHAPE_TYPE.LINE or s._element.tag.endswith("cxnSp"):
        x1, y1, x2, y2 = (v.pt for v in (s.begin_x, s.begin_y, s.end_x, s.end_y))
        d = 5
        if abs(x2 - x1) > abs(y2 - y1):
            head = f"{x2},{y2} {x2 - 2 * d},{y2 - d} {x2 - 2 * d},{y2 + d}"
        else:
            head = f"{x2},{y2} {x2 - d},{y2 - 2 * d} {x2 + d},{y2 - 2 * d}"
        return (f'<svg style="position:absolute;left:0;top:0" width="960pt" height="540pt" viewBox="0 0 960 540">'
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#18181B" stroke-width="2"/>'
                f'<polygon points="{head}" fill="#18181B"/></svg>')
    sp = s._element.spPr
    geometry = sp.find(f"{A}prstGeom")
    kind = geometry.get("prst") if geometry is not None else "rect"
    if rgb(sp):
        style += f"background:{rgb(sp)};"
    if rgb(sp.find(f"{A}ln")):
        style += f"box-shadow:inset 0 0 0 1pt {rgb(sp.find(A + 'ln'))};border:0.8pt solid {rgb(sp.find(A + 'ln'))};box-sizing:border-box;"
    style += {"roundRect": "border-radius:8pt;", "ellipse": "border-radius:50%;"}.get(kind, "")
    inner = text_html(s.text_frame, w, h) if s.has_text_frame else ""
    return f'<div style="{style}">{inner}</div>'


def text_html_cell(cell, w, h):
    class Frame:
        paragraphs = cell.text_frame.paragraphs
        vertical_anchor = cell.vertical_anchor
    return text_html(Frame, w, h, (cell.margin_left.pt, cell.margin_top.pt))


def main(source=HERE / "build/CIRRUS-slides.pptx", target=HERE / "build/SLIDES-PREVIEW.pdf"):
    deck = Presentation(source)
    pages = ["".join(shape_html(s) for s in slide.shapes) for slide in deck.slides]
    html = ("<!doctype html><html lang=\"en-US\"><title>CIRRUS · Slide preview</title><style>@page{size:960pt 540pt;margin:0}body{margin:0}"
            "section{position:relative;width:960pt;height:540pt;break-after:page;overflow:hidden}"
            "section:last-child{break-after:auto}</style>"
            + "".join(f"<section>{p}</section>" for p in pages))
    HTML(string=html).write_pdf(target)
    print(f"{Path(target).name}: {len(pages)} slides")


if __name__ == "__main__":
    main(*sys.argv[1:3])
