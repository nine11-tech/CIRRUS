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
FONT = "Lato"
NAVY, INK = "102439", "142B40"
PAPER, WHITE = "F4F7FA", "FFFFFF"
TEAL, PALE = "00685F", "DDEFEA"
MUTED, RULE = "436077", "CEDBE5"
MINT = "86E0CB"


@cache
def font(size, bold):
    pattern = f"{FONT}:style={'Bold' if bold else 'Regular'}"
    path = subprocess.check_output(["fc-match", "-f", "%{file}", pattern], text=True)
    return ImageFont.truetype(path, size * 4)


@dataclass(frozen=True)
class Block:
    x: int
    y: int
    w: int
    h: int
    color: str
    text: str = ""
    size: int = 0
    bold: bool = False
    center: bool = False

    def __post_init__(self):
        if self.x < 0 or self.y < 0 or self.x + self.w > WIDTH or self.y + self.h > HEIGHT:
            raise ValueError(f"Slide element out of bounds: {self}")
        if self.text:
            if self.h < self.size * 1.1:
                raise ValueError(f"Text box too short: {self.text}")
            advance = font(self.size, self.bold).getlength(self.text) / 4
            if advance + 5 > self.w:
                raise ValueError(f"Text box too narrow ({advance:.1f} > {self.w - 5}): {self.text}")


def label(x, y, w, h, text, size, color=INK, *, bold=False, center=False):
    return Block(x, y, w, h, color, text, size, bold, center)


def cover(slide, date):
    return [
        Block(0, 0, WIDTH, HEIGHT, NAVY),
        Block(52, 49, 56, 5, MINT),
        label(52, 65, 840, 30, "ARCHITECTURE DES SERVICES CLOUD  /  GROUPE 5", 17, MINT,
              bold=True),
        label(50, 116, 830, 103, slide["title"], 88, WHITE, bold=True),
        label(54, 227, 830, 62, slide["subtitle"][0], 46, WHITE),
        label(54, 289, 830, 62, slide["subtitle"][1], 46, WHITE),
        Block(54, 420, 852, 1, "526A7C"),
        label(54, 443, 851, 34, f"Soutenance préliminaire  ·  {date}", 26, MINT, bold=True),
    ]


def rows(items):
    blocks = []
    for index, (heading, *body) in enumerate(items):
        y = 145 + 95 * index
        blocks.extend([
            Block(52, y, 856, 80, WHITE),
            Block(52, y, 5, 80, TEAL),
            label(72, y + 20, 232, 40, heading, 28, bold=True),
        ])
        line_y, line_height = (y + 20, 40) if len(body) == 1 else (y + 8, 32)
        for line_index, line in enumerate(body):
            blocks.append(label(302, line_y + line_index * line_height, 588, line_height, line, 26))
    return blocks


def steps(items):
    blocks = []
    for index, (heading, first, second) in enumerate(items):
        x = 52 + 222 * index
        blocks.extend([
            Block(x, 186, 190, 194, WHITE),
            Block(x, 186, 190, 6, TEAL),
            label(x + 8, 208, 174, 43, heading, 26, TEAL, bold=True, center=True),
            label(x + 8, 268, 174, 34, first, 25, center=True),
            label(x + 8, 304, 174, 34, second, 25, center=True),
        ])
        if index < len(items) - 1:
            blocks.append(label(x + 190, 260, 32, 40, "→", 26, TEAL, bold=True, center=True))
    return blocks


def architecture(slide):
    blocks = [
        Block(52, 132, 856, 43, NAVY),
        label(58, 136, 844, 34, slide["web"][0], 25, WHITE, bold=True, center=True),
        label(459, 176, 42, 29, "↓", 24, TEAL, bold=True, center=True),
        Block(52, 204, 856, 132, WHITE),
    ]
    for index, service in enumerate(slide["services"]):
        x = 62 + 169 * index
        blocks.extend([
            Block(x, 215, 160, 43, PALE),
            label(x + 2, 219, 156, 35, service, 25, TEAL, bold=True, center=True),
        ])
    for index, component in enumerate(slide["platform"]):
        x = 88 + 410 * index
        blocks.append(label(x, 275, 374, 38, component, 25, bold=True, center=True))
    blocks.extend([
        label(53, 339, 854, 33, "k3s · 3 VM Nova cibles · 1 PC physique", 25, center=True),
        Block(52, 380, 856, 57, NAVY),
        label(70, 389, 394, 39, slide["cloud"][0], 25, WHITE, center=True),
        label(485, 389, 405, 39, slide["cloud"][1], 25, WHITE, center=True),
    ])
    return blocks


def layout(slide, speaker, number, total, date):
    if slide["layout"] == "cover":
        return cover(slide, date)
    blocks = [
        Block(0, 0, WIDTH, HEIGHT, PAPER),
        Block(52, 37, 43, 4, TEAL),
        label(108, 24, 800, 28, slide["status"], 16, TEAL, bold=True),
        label(50, 63, 860, 56, slide["title"], 42, bold=True),
        Block(52, 455, 856, 1, RULE),
        label(52, 460, 856, 34, slide["evidence"], 23, TEAL, bold=True),
        label(52, 503, 747, 24, f"{speaker['id']}  ·  {speaker['name']}", 15, MUTED),
        label(842, 503, 66, 24, f"{number:02d} / {total:02d}", 15, MUTED, center=True),
    ]
    if slide["layout"] == "architecture":
        return blocks + architecture(slide)
    render = {"rows": rows, "steps": steps}[slide["layout"]]
    return blocks + render(slide["items"])


def pptx_block(slide, block):
    geometry = [Pt(value) for value in (block.x, block.y, block.w, block.h)]
    color = RGBColor.from_string(block.color)
    if not block.text:
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *geometry)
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
        return (f'<rect x="{block.x}" y="{block.y}" width="{block.w}" '
                f'height="{block.h}" fill="{color}"/>')
    x = block.x + block.w / 2 if block.center else block.x
    y = block.y + block.h / 2 + block.size * 0.35
    weight = "700" if block.bold else "400"
    anchor = "middle" if block.center else "start"
    return (f'<text x="{x}" y="{y}" fill="{color}" font-family="{FONT}" '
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

        blocks = layout(spec, speaker, number, len(slides), model["date"])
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
