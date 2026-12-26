"""Export the editable CIRRUS slide model to native PowerPoint shapes and vector PDF."""

import argparse
from dataclasses import dataclass
from functools import cache
from html import escape
import json
from pathlib import Path
import subprocess

from PIL import ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Pt
from weasyprint import HTML


WIDTH, HEIGHT = 960, 540
FONT = "Liberation Sans"  # Montserrat and Poppins are preferred when installed; this machine lacks both.
FONT_STACK = "'Liberation Sans', sans-serif"
COURSE = "Architecture des services cloud"
INK, PAPER, WHITE = "000000", "FFFFFF", "FFFFFF"
GREY = "D9D9D9"  # dots and thin lines only
BLUE = "1F4E79"  # arrows and links inside diagrams only
# Legacy names mapped onto the monochrome palette.
NAVY, TEAL, PALE = INK, INK, WHITE
MUTED, RULE, MINT = INK, GREY, BLUE
SPLIT = 400  # width of the black half on split slides


@cache
def font(size, bold):
    pattern = f"{FONT}:style={'Bold' if bold else 'Regular'}"
    path = subprocess.check_output(["fc-match", "-f", "%{file}", pattern], text=True)
    return ImageFont.truetype(path, size * 4)


def advance(text, size, bold=False):
    return font(size, bold).getlength(text) / 4


@dataclass(frozen=True)
class Block:
    x: float
    y: float
    w: float
    h: float
    color: str
    text: str = ""
    size: int = 0
    bold: bool = False
    center: bool = False
    shape: str = "rect"  # rect or oval
    stroke: float = 0  # 0 fills the shape; otherwise the outline width in points

    def __post_init__(self):
        if self.x < 0 or self.y < 0 or self.x + self.w > WIDTH or self.y + self.h > HEIGHT:
            raise ValueError(f"Slide element out of bounds: {self}")
        if self.shape not in ("rect", "oval"):
            raise ValueError(f"Unknown shape: {self.shape}")
        if self.text:
            if self.h < self.size * 1.1:
                raise ValueError(f"Text box too short: {self.text}")
            width = advance(self.text, self.size, self.bold)
            if width + 5 > self.w:
                raise ValueError(f"Text box too narrow ({width:.1f} > {self.w - 5}): {self.text}")


def label(x, y, w, h, text, size, color=INK, *, bold=False, center=False):
    return Block(x, y, w, h, color, text, size, bold, center)


def box(x, y, w, h, color=INK, *, shape="rect", stroke=0):
    return Block(x, y, w, h, color, shape=shape, stroke=stroke)


def right_label(right, y, h, text, size, color=INK):
    width = round(advance(text, size))
    return label(right - width, y, width + 6, h, text, size, color)


def wrap(text, size, bold, width):
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if current and advance(trial, size, bold) + 5 > width:
            lines.append(current)
            current = word
        else:
            current = trial
    return lines + [current]


def dots(x0, y0, columns, rows, step=12, skip=None):
    blocks = []
    for row in range(rows):
        for column in range(columns):
            x, y = x0 + column * step, y0 + row * step
            if skip and skip[0] - 4 <= x <= skip[2] + 1 and skip[1] - 4 <= y <= skip[3] + 1:
                continue
            blocks.append(box(x, y, 3, 3, GREY))
    return blocks


def cover(slide, date, speakers):
    names = "  ·  ".join(person["name"] for person in speakers)
    title = (360, 107, 600, 191)
    return [
        box(0, 0, WIDTH, HEIGHT, PAPER),
        *dots(58, 44, 29, 8, step=30, skip=title),
        box(360, 107, 240, 84),
        label(362, 117, 236, 64, slide["title"].upper(), 48, WHITE, bold=True, center=True),
        label(80, 316, 800, 30, " ".join(slide["subtitle"]), 22, center=True),
        label(80, 360, 800, 18, f"{COURSE} — Groupe 5".upper(), 11, bold=True, center=True),
        label(80, 380, 800, 18, f"Soutenance préliminaire — {date}".upper(), 11, center=True),
        box(456, 414, 48, 4),
        label(80, 428, 800, 16, "RÉALISÉ PAR", 10, bold=True, center=True),
        label(80, 448, 800, 20, names, 13, center=True),
    ]


def heading(slide, x, width, color=INK, size=26):
    blocks = [label(x, 26, width, 16, slide["status"], 10, color, bold=True)]
    y = 48
    for line in wrap(slide["title"].upper(), size, True, width):
        blocks.append(label(x, y, width, size + 6, line, size, color, bold=True))
        y += size + 6
    blocks.append(box(x, y + 8, 48, 6, color))
    return blocks


def evidence(text, x, y, width, color=INK):
    blocks = [box(x, y + 7, 6, 6, color)]
    for index, line in enumerate(wrap(text, 12, False, width - 14)):
        blocks.append(label(x + 14, y + 18 * index, width - 14, 20, line, 12, color))
    return blocks


def footer(speaker, number, total, split):
    return [
        box(52, 486, 856, 0.75, GREY),
        label(52, 494, 300, 16, f"{COURSE} — Groupe 5", 10, WHITE if split else INK),
        label(380, 494, 200, 16, f"{speaker['id']} · {speaker['name']}", 10, center=True),
        right_label(908, 494, 16, f"{number} / {total}", 10),
    ]


def rows(slide, split):
    ink = WHITE if split else INK
    # The black half anchors split slides; a dot field balances the plain ones.
    blocks = [box(0, 0, SPLIT, HEIGHT, INK)] if split else dots(52, 220, 22, 11, step=14)
    blocks += heading(slide, 52, 316, ink)
    lines = wrap(slide["evidence"], 12, False, 302)
    blocks += evidence(slide["evidence"], 52, 452 - 18 * len(lines), 316, ink)
    for index, (title, *body) in enumerate(slide["items"]):
        y = 128 + 104 * index
        blocks += [box(440, y + 7, 9, 9), label(462, y, 446, 22, title, 16, bold=True)]
        text = [line for part in body for line in wrap(part, 14, False, 446)]
        for line_index, line in enumerate(text):
            blocks.append(label(462, y + 28 + 21 * line_index, 446, 20, line, 14))
    return blocks


def steps(slide):
    blocks = heading(slide, 52, 700)
    for index, (title, first, second) in enumerate(slide["items"]):
        x = 52 + 222 * index
        if index < len(slide["items"]) - 1:
            blocks.append(box(x + 123, 197, 166, 1.5, GREY))
        blocks += [
            box(x + 67, 170, 56, 56),
            label(x + 69, 180, 52, 36, str(index + 1), 26, WHITE, bold=True, center=True),
            label(x + 4, 246, 182, 22, title.upper(), 15, bold=True, center=True),
            label(x + 4, 276, 182, 20, first, 14, center=True),
            label(x + 4, 298, 182, 20, second, 14, center=True),
        ]
    return blocks + evidence(slide["evidence"], 52, 452, 856)


def architecture(slide):
    blocks = heading(slide, 52, 700) + [
        box(52, 108, 856, 40),
        label(58, 112, 844, 32, slide["web"][0], 17, WHITE, bold=True, center=True),
        label(459, 151, 42, 24, "↓", 18, BLUE, bold=True, center=True),
        box(52, 180, 856, 136, stroke=1.5),
    ]
    for index, service in enumerate(slide["services"]):
        x = 64 + 168 * index
        blocks += [
            box(x, 194, 160, 42, stroke=1),
            label(x + 2, 199, 156, 32, service, 15, bold=True, center=True),
        ]
    for index, component in enumerate(slide["platform"]):
        blocks.append(label(88 + 410 * index, 254, 374, 36, component, 16, bold=True, center=True))
    return blocks + [
        label(53, 322, 854, 26, "k3s · 3 VM Nova cibles · 1 PC physique", 14, center=True),
        box(52, 354, 856, 46),
        label(70, 360, 394, 34, slide["cloud"][0], 16, WHITE, center=True),
        label(485, 360, 405, 34, slide["cloud"][1], 16, WHITE, center=True),
    ] + evidence(slide["evidence"], 52, 452, 856)


def layers(slide):
    left, width, top, height, pitch = 140, 768, 102, 28, 42
    lane = 884  # vertical link lane kept free on the right of the narrowed rows
    rows_spec = slide["layers"]
    links = slide.get("links", [])
    row_of = {part: index for index, parts in enumerate(rows_spec) for part in parts}
    narrowed = set()
    for source, target in links:
        narrowed.update(range(row_of[source] + 1, row_of[target]))
    blocks = heading(slide, 52, 700)
    filled = len(rows_spec) - slide["tiers"][-1][1]  # infrastructure rows are solid
    first = 0
    for name, count in slide["tiers"]:
        y = top + pitch * first
        tall = pitch * (count - 1) + height
        blocks += [box(52, y, 76, tall), label(54, y + tall / 2 - 10, 72, 20, name, 13, WHITE,
                                                 bold=True, center=True)]
        first += count
    cells, centres = {}, []
    for index, parts in enumerate(rows_spec):
        y = top + pitch * index
        span = lane - 24 - left if index in narrowed else width
        free = span - 8 * (len(parts) - 1)
        if len(parts) == 2:  # two unequal labels: size each cell to its text
            natural = [advance(part, 12, True) + 40 for part in parts]
            widths = [free * value / sum(natural) for value in natural]
        else:
            widths = [free / len(parts)] * len(parts)
        x = left
        for part, cell in zip(parts, widths):
            solid = index >= filled
            blocks += [
                box(x, y, cell, height) if solid else box(x, y, cell, height, stroke=1.2),
                label(x + 2, y + 4, cell - 4, 20, part, 12, WHITE if solid else INK,
                      bold=len(parts) > 1 or index == 0, center=True),
            ]
            cells[part] = (x, y, cell)
            x += cell + 8
        centres.append(left + widths[0] / 2 if len(parts) == 2 else left + span / 2)
    for index in range(len(rows_spec) - 1):
        y = top + pitch * index + height
        blocks.append(label(centres[index + 1] - 10, y, 20, 14, "↓", 11, BLUE, bold=True,
                            center=True))
    if links:
        target = cells[links[0][1]]
        sources = [cells[source] for source, _ in links]
        bus = sources[0][1] + height + 7
        start = min(x + w / 2 for x, _, w in sources)
        for x, y, w in sources:
            blocks.append(box(x + w / 2 - 1, y + height, 2, 8, BLUE))
        blocks += [
            box(start - 1, bus - 1, lane - start + 2, 2, BLUE),
            box(lane - 1, bus - 1, 2, target[1] - bus - 11, BLUE),
            label(lane - 8, target[1] - 13, 16, 13, "▼", 10, BLUE, center=True),
        ]
    return blocks + evidence(slide["evidence"], 52, 452, 856)


def node(kind, lines, x, y, w=140, h=68):
    color = WHITE if kind == "human" else INK
    if kind == "human":
        blocks = [box(x, y, w, h)]
    else:
        blocks = [box(x, y, w, h, shape="oval" if kind == "event" else "rect", stroke=1.5)]
    if len(lines) == 1:
        return blocks + [label(x + 6, y + h / 2 - 11, w - 12, 22, lines[0], 13, color,
                               bold=True, center=True)]
    return blocks + [
        label(x + 6, y + 14, w - 12, 20, lines[0], 13, color, bold=True, center=True),
        label(x + 6, y + 36, w - 12, 18, lines[1], 11, color, center=True),
    ]


def pipeline(slide):
    blocks = heading(slide, 52, 700)
    nodes = slide["nodes"]
    first_row, top, second = 5, 128, 262
    def centre(column):
        return 52 + 179 * column + 70
    for index, (kind, *lines) in enumerate(nodes):
        column, y = (index, top) if index < first_row else (index - first_row, second)
        x = 52 + 179 * column
        blocks += node(kind, lines, x, y)
        last_in_row = index == first_row - 1 or index == len(nodes) - 1
        if not last_in_row:
            blocks.append(label(x + 141, y + 20, 37, 28, "→", 20, BLUE, bold=True, center=True))
    bend = top + 68 + 20
    blocks += [
        box(centre(first_row - 1) - 1, top + 68, 2, 21, BLUE),
        box(centre(0) - 1, bend - 1, centre(first_row - 1) - centre(0) + 2, 2, BLUE),
        box(centre(0) - 1, bend - 1, 2, second - bend - 9, BLUE),
        label(centre(0) - 8, second - 13, 16, 13, "▼", 10, BLUE, center=True),
    ]
    legend = [("oval", "Événement Kafka v1"), ("human", "Décision humaine"),
              ("rect", "Composant ou stockage")]
    x = 52
    for kind, text in legend:
        if kind == "human":
            blocks.append(box(x, 376, 22, 14))
        else:
            blocks.append(box(x, 376, 22, 14, shape=kind, stroke=1.2))
        blocks.append(label(x + 30, 373, 200, 20, text, 12))
        x += 44 + advance(text, 12) + 20
    return blocks + evidence(slide["evidence"], 52, 452, 856)


def layout(slide, speaker, number, total, date, speakers):
    if slide["layout"] == "cover":
        return cover(slide, date, speakers)
    split = slide["layout"] == "rows" and number % 2 == 1
    blocks = [box(0, 0, WIDTH, HEIGHT, PAPER)]
    if slide["layout"] != "rows" or split:
        blocks += dots(800, 26, 10, 3)
    if slide["layout"] == "rows":
        blocks += rows(slide, split)
    else:
        render = {"steps": steps, "architecture": architecture, "layers": layers,
                  "pipeline": pipeline}[slide["layout"]]
        blocks += render(slide)
    return blocks + footer(speaker, number, total, split)


def pptx_block(slide, block):
    geometry = [Pt(value) for value in (block.x, block.y, block.w, block.h)]
    color = RGBColor.from_string(block.color)
    if not block.text:
        kind = MSO_SHAPE.OVAL if block.shape == "oval" else MSO_SHAPE.RECTANGLE
        shape = slide.shapes.add_shape(kind, *geometry)
        if block.stroke:
            shape.fill.background()
            shape.line.color.rgb = color
            shape.line.width = Pt(block.stroke)
        else:
            shape.fill.solid()
            shape.fill.fore_color.rgb = color
            shape.line.fill.background()
        return
    frame = slide.shapes.add_textbox(*geometry).text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = False
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.CENTER if block.center else PP_ALIGN.LEFT
    text = paragraph.add_run()
    text.text = block.text
    text.font.name = FONT
    text.font.size = Pt(block.size)
    text.font.bold = block.bold
    text.font.color.rgb = color


def svg_block(block):
    color = f"#{block.color}"
    if not block.text:
        inset = block.stroke / 2
        paint = (f'fill="none" stroke="{color}" stroke-width="{block.stroke}"'
                 if block.stroke else f'fill="{color}"')
        if block.shape == "oval":
            return (f'<ellipse cx="{block.x + block.w / 2}" cy="{block.y + block.h / 2}" '
                    f'rx="{block.w / 2 - inset}" ry="{block.h / 2 - inset}" {paint}/>')
        return (f'<rect x="{block.x + inset}" y="{block.y + inset}" '
                f'width="{block.w - 2 * inset}" height="{block.h - 2 * inset}" {paint}/>')
    x = block.x + block.w / 2 if block.center else block.x
    y = block.y + block.h / 2 + block.size * 0.35
    weight = "700" if block.bold else "400"
    anchor = "middle" if block.center else "start"
    return (f'<text x="{x}" y="{y}" fill="{color}" font-family="{escape(FONT_STACK)}" '
            f'font-weight="{weight}" font-size="{block.size}" text-anchor="{anchor}">'
            f'{escape(block.text)}</text>')


def timecode(seconds):
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes:02d}:{remainder:02d}"


def export(model, output):
    output.mkdir(parents=True, exist_ok=True)
    slides = model["slides"]
    speakers = {person["id"]: person for person in model["speakers"]}
    ordered = list(dict.fromkeys(slide["speaker"] for slide in slides))
    if ordered != list(speakers) or len(ordered) != 5:
        raise ValueError("Expected five speaking slots in R1–R5 order")

    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(WIDTH), Pt(HEIGHT)
    deck.core_properties.title = model["title"]
    deck.core_properties.author = "CIRRUS · Groupe 5"
    deck.core_properties.language = "fr-FR"
    pages = []
    notes = ["# Notes de soutenance · CIRRUS", "", "Minutage proposé. Répétition à consigner.", ""]
    elapsed, previous = 0, None
    for number, spec in enumerate(slides, start=1):
        speaker = speakers[spec["speaker"]]
        if spec["speaker"] != previous:
            end = elapsed + sum(s["seconds"] for s in slides if s["speaker"] == spec["speaker"])
            notes.extend([
                f"## {speaker['id']} · {speaker['name']} · {timecode(elapsed)}–{timecode(end)}",
                "", speaker["role"], "",
            ])
        interval = f"{timecode(elapsed)}–{timecode(elapsed + spec['seconds'])}"
        heading = f"{number:02d} · {interval} · {spec['title']}"
        notes.extend([f"### {heading}", "", spec["note"], ""])
        previous = spec["speaker"]
        elapsed += spec["seconds"]

        blocks = layout(spec, speaker, number, len(slides), model["date"], model["speakers"])
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for block in blocks:
            pptx_block(slide, block)
        slide.notes_slide.notes_text_frame.text = (
            f"{speaker['id']} · {speaker['name']} · {heading}\n{spec['note']}"
        )
        vector = "".join(svg_block(block) for block in blocks)
        pages.append(
            f'<section><svg width="{WIDTH}pt" height="{HEIGHT}pt" '
            f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
            f'aria-label="{escape(spec["title"], quote=True)}">{vector}</svg></section>'
        )

    css = (
        f"@page {{size:{WIDTH}pt {HEIGHT}pt;margin:0}} "
        "body{margin:0} section{break-after:page} section:last-child{break-after:auto} "
        "svg{display:block}"
    )
    html = f'<!doctype html><html lang="fr"><title>{escape(model["title"])}</title>'
    html += f"<style>{css}</style><body>{''.join(pages)}</body></html>"
    deck.save(output / "CIRRUS-soutenance-preliminaire.pptx")
    HTML(string=html).write_pdf(output / "CIRRUS-soutenance-preliminaire.pdf")
    (output / "notes-orateurs.md").write_text("\n".join(notes), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = Path(__file__).with_name("diapositives.json")
    export(json.loads(source.read_text(encoding="utf-8")), args.output)


if __name__ == "__main__":
    main()
