"""Fabrique build/CIRRUS-slides-enseignant.pptx depuis diapositives.toml et noms.json.

    python3 -B exporter_diapositives.py [--captures DOSSIER] [--noms FICHIER] [--output FICHIER]

Les captures d'ecran ne sont pas dans Git. Sans elles, un cadre gris prend leur place.
Un texte trop long est signale avec le numero de la diapositive : le fichier est quand meme
fabrique, pour voir le probleme, et la commande finit en erreur.
"""

import argparse
import csv
from functools import cache
import io
import json
import re
from pathlib import Path
import subprocess
import sys
import tomllib

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Pt

HERE = Path(__file__).resolve().parent
WIDTH, HEIGHT = 960, 540
LEFT, RIGHT = 48, 912
FONT = "Arial"
INK, WHITE, PANEL, LINE, MUTED = "18181B", "FFFFFF", "F1F3EA", "C9CFBC", "4B5147"
LIME, LILAC, AMBER, ROSE = "D1FB46", "DFD3FF", "FFE9B8", "FFDAD6"
MIN_SIZE = 12
TAGS = {
    "demo": ("DÉMO SYNTHÉTIQUE · RÉPONSES SCRIPTÉES", LIME),
    "target": ("CONCEPTION CIBLE · NON OBSERVÉE", LILAC),
    "local": ("ESSAIS LOCAUX", LIME),
    "localdemo": ("ESSAIS LOCAUX · DÉMO SYNTHÉTIQUE", LIME),
    "past": ("INFRASTRUCTURE SEULEMENT", LILAC),
    "missing": ("NON PROUVÉ", ROSE),
}


@cache
def font(size, bold):
    style = "Bold" if bold else "Regular"
    path = subprocess.check_output(["fc-match", "-f", "%{file}", f"{FONT}:style={style}"], text=True)
    return ImageFont.truetype(path, round(size * 4))


def line_count(text, size, bold, width):
    lines, current = 1, ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if font(size, bold).getlength(trial) / 4 * 1.03 > width:
            # A single word wider than the box is broken over two lines.
            lines, current = lines + 1, word
        else:
            current = trial
    return lines


@cache
def flow_diagram():
    """Dessine la diapositive 4 avec Graphviz ; « résultats » passe a droite de sa fleche."""
    laid = subprocess.run(["dot", "-Tdot", str(HERE / "figures/diapositive-4.dot")],
                          capture_output=True, text=True, check=True).stdout
    laid, count = re.subn(
        r"re -> pg\s*\[.*?\];",
        lambda m: re.sub(r'lp="([\d.]+),', lambda p: f'lp="{float(p[1]) + 38},', m[0]), laid, flags=re.S)
    if count != 1:
        raise ValueError("Arrow re -> pg not found in diapositive-4.dot")
    return subprocess.run(["neato", "-n2", "-Tpng", "-Gdpi=260"], input=laid.encode(),
                          capture_output=True, check=True).stdout


class PictureError(Exception):
    pass


class Canvas:
    captures, missing, problems = None, set(), []

    def __init__(self, slide, label=""):
        self.slide, self.label = slide, label

    def problem(self, message):
        self.problems.append(f"{self.label}: {message}")

    def box(self, x, y, w, h, fill=None, line=None, shape="round", name="Forme", weight=1):
        if x < 0 or y < 0 or x + w > WIDTH or y + h > HEIGHT:
            raise ValueError(f"Out of bounds: {name}")
        kind = {"round": MSO_SHAPE.ROUNDED_RECTANGLE, "rect": MSO_SHAPE.RECTANGLE,
                "oval": MSO_SHAPE.OVAL}[shape]
        item = self.slide.shapes.add_shape(kind, Pt(x), Pt(y), Pt(w), Pt(h))
        item.name = name
        item.shadow.inherit = False
        if shape == "round":
            item.adjustments[0] = min(0.5, 8 / min(w, h))
        if fill:
            item.fill.solid()
            item.fill.fore_color.rgb = RGBColor.from_string(fill)
        else:
            item.fill.background()
        if line:
            item.line.color.rgb = RGBColor.from_string(line)
            item.line.width = Pt(weight)
        else:
            item.line.fill.background()

    def fill_text(self, frame, paragraphs, size, color, bold, align, anchor):
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.word_wrap = True
        frame.vertical_anchor = {"top": MSO_ANCHOR.TOP, "middle": MSO_ANCHOR.MIDDLE}[anchor]
        for index, text in enumerate(paragraphs):
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            paragraph.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
            paragraph.line_spacing = Pt(size * 1.2)
            paragraph.space_before = Pt(0 if index == 0 else 5)
            run = paragraph.add_run()
            run.text = text
            run.font.name, run.font.size, run.font.bold = FONT, Pt(size), bold
            run.font.color.rgb = RGBColor.from_string(color)
            run._r.get_or_add_rPr().set("lang", "fr-FR")

    def text(self, x, y, w, h, content, size=16, color=INK, bold=False, align="left",
             anchor="top", title=False):
        paragraphs = [content] if isinstance(content, str) else content
        if size < MIN_SIZE:
            raise ValueError(f"Font too small: {content}")
        needed = sum(line_count(p, size, bold, w) for p in paragraphs) * size * 1.2
        needed += 5 * (len(paragraphs) - 1)
        if needed > h + 0.5:
            lines = sum(line_count(p, size, bold, w) for p in paragraphs)
            room = max(1, int((h + 0.5) / (size * 1.2)))
            self.problem(f"text too long, it needs {lines} lines and there is room for {room}. "
                         f"Make it shorter: \"{' / '.join(paragraphs)}\"")
        if x < 0 or y < 0 or x + w > WIDTH or y + h > HEIGHT:
            raise ValueError(f"Out of bounds: {content}")
        if title:
            item = self.slide.shapes.title
            item.left, item.top, item.width, item.height = Pt(x), Pt(y), Pt(w), Pt(h)
        else:
            item = self.slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
        self.fill_text(item.text_frame, paragraphs, size, color, bold, align, anchor)

    def arrow(self, x1, y1, x2, y2, color=INK):
        item = self.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Pt(x1), Pt(y1), Pt(x2), Pt(y2))
        item.name = "Flèche"
        item.line.color.rgb, item.line.width = RGBColor.from_string(color), Pt(2)
        line = item.line._get_or_add_ln()
        line.append(line.makeelement(
            "{http://schemas.openxmlformats.org/drawingml/2006/main}tailEnd", {"type": "triangle"}))

    def image(self, path, x, y, w, alt, crop=None):
        """Crop real pixels, keep the aspect ratio, return the displayed height."""
        if isinstance(path, bytes):
            source, name = io.BytesIO(path), "Schéma"
        else:
            source, name = self.captures / path, Path(path).stem
        if isinstance(path, bytes) or source.is_file():
            with Image.open(source) as opened:
                picture = opened.convert("RGB")
            if crop and (picture.width < crop[2] or picture.height < crop[3]):
                raise PictureError(f"{path}: the picture is too small. It needs {crop[2]} x {crop[3]} pixels or more")
            if crop:
                picture = picture.crop(crop)
        else:
            self.missing.add(path)
            picture = Image.new("RGB", (crop[2] - crop[0], crop[3] - crop[1]), "#D9DDD2")
            ImageDraw.Draw(picture).text((picture.width / 2, picture.height / 2), f"Capture à ajouter : {name}",
                                         font=font(9, True), fill="#4B5147", anchor="mm")
        h = w * picture.height / picture.width
        data = io.BytesIO()
        picture.save(data, "PNG")
        if x + w > WIDTH or y + h > HEIGHT:
            raise ValueError(f"Image out of bounds: {name}")
        item = self.slide.shapes.add_picture(data, Pt(x), Pt(y), Pt(w), Pt(h))
        item.line.color.rgb, item.line.width = RGBColor.from_string(LINE), Pt(1)
        item.name = name
        item._element.nvPicPr.cNvPr.set("descr", alt)
        return h

    def table(self, x, y, widths, row_h, data, size, fills=None, center=()):
        for row in data:
            for column, value in enumerate(row):
                if line_count(value, size, True, widths[column] - 16) > 1:
                    self.problem(f"text too long for the table. Make it shorter: \"{value}\"")
        frame = self.slide.shapes.add_table(len(data), len(widths), Pt(x), Pt(y), Pt(sum(widths)),
                                            Pt(row_h * len(data)))
        frame.name = "Tableau"
        table = frame.table
        for column, width in enumerate(widths):
            table.columns[column].width = Pt(width)
        for r, row in enumerate(data):
            table.rows[r].height = Pt(row_h)
            for c, value in enumerate(row):
                cell = table.cell(r, c)
                cell.fill.solid()
                fill = INK if r == 0 else (fills or {}).get((r, c), WHITE if r % 2 else PANEL)
                cell.fill.fore_color.rgb = RGBColor.from_string(fill)
                self.fill_text(cell.text_frame, [value], size, WHITE if r == 0 else INK,
                               r == 0 or (r, c) in (fills or {}), "center" if c in center else "left",
                               "middle")
                cell.margin_left = cell.margin_right = Pt(8)
                cell.margin_top = cell.margin_bottom = Pt(2)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE

    def card(self, x, y, w, h, heading, body, fill=PANEL, size=18, body_size=16):
        self.box(x, y, w, h, fill, name=heading)
        self.text(x + 16, y + 12, w - 32, size * 1.25, heading, size, bold=True)
        self.text(x + 16, y + 16 + size * 1.25, w - 32, h - 26 - size * 1.25, body, body_size)

    def stat(self, x, y, w, h, value, caption, fill=PANEL, size=48):
        self.box(x, y, w, h, fill, name=f"{value} {caption}")
        self.text(x + 16, y + 10, w - 32, size * 1.2, value, size, bold=True)
        self.text(x + 16, y + 14 + size * 1.2, w - 32, h - 22 - size * 1.2, caption, 20)


def cover(c, s, model):
    c.box(0, 0, WIDTH, HEIGHT, INK, shape="rect", name="Fond")
    c.box(48, 56, 250, 30, LIME, name="Étiquette")
    c.text(48, 56, 250, 30, "DÉMONSTRATION SYNTHÉTIQUE", 14, bold=True, align="center", anchor="middle")
    c.text(48, 108, 800, 90, s["title"], 72, WHITE, True, title=True)
    c.text(48, 204, 820, 34, s["subtitle"], 24, WHITE)
    c.text(48, 262, 820, 26, s["edition"], 18, LIME, True)
    c.text(48, 290, 820, 24, s["defense"], 16, WHITE)
    for index, person in enumerate(model["speakers"]):
        x = 48 + index * 175.5
        c.box(x, 366, 162, 118, "2B2B30", name=person["name"])
        c.text(x + 12, 378, 138, 20, person["id"], 14, LIME, True)
        size = next(z for z in (16, 15, 14, 13, 12) if line_count(person["name"], z, True, 138) <= 2 and
                    all(font(z, True).getlength(w) / 4 <= 136 for w in person["name"].split()))
        c.text(x + 12, 400, 138, 40, person["name"], size, WHITE, True)
        c.text(x + 12, 442, 138, 36, person["role"], 13, WHITE)


def journey(c, s, _):
    h1 = c.image("01-sign-in.png", 48, 92, 336, "Écran de connexion de la démo synthétique", (40, 0, 1400, 590))
    c.text(48, 92 + h1 + 6, 336, 22, s["captions"][0], 16, bold=True)
    y = 92 + h1 + 44
    h2 = c.image("02-dashboard.png", 48, y, 336, "Tableau de bord avec un module autorisé", (40, 0, 1400, 575))
    c.text(48, y + h2 + 6, 336, 22, s["captions"][1], 16, bold=True)
    h3 = c.image("05-session-roster.png", 412, 92, 500, "Liste officielle de six étudiants fictifs", (276, 0, 1392, 722))
    c.text(412, 92 + h3 + 6, 500, 22, s["captions"][2], 16, bold=True)


def decide(c, s, _):
    c.text(48, 88, 470, 22, s["captions"][0], 16, bold=True)
    c.image("13-attendance-correction.png", 48, 114, 480, "Décision, motif et confirmation d’absence par étudiant", (296, 584, 1366, 1198))
    c.text(552, 88, 360, 22, s["captions"][1], 16, bold=True)
    c.image("17-export-success.png", 552, 114, 360, "Résultat final : quatre présents et deux absents", (545, 331, 1215, 629))
    for index, (value, caption) in enumerate(s["stats"]):
        x = 552 + index * 123
        c.box(x, 296, 114, 88, [PANEL, LIME, LILAC][index], name=caption)
        c.text(x + 8, 304, 98, 36, value, 28, bold=True, align="center")
        c.text(x + 4, 342, 106, 36, caption, 14, align="center")
    c.text(48, 400, 864, 48, "Un visage manqué ne suffit jamais à marquer un absent.", 22, bold=True, anchor="middle")


def workflow(c, s, _):
    c.image(flow_diagram(), 86, 80, 788, "Conception cible des cinq services, de Swift, PostgreSQL et Kafka")
    for index, (name, body) in enumerate(s["callouts"]):
        x = 48 + index * 438
        c.box(x, 430, 426, 40, [LIME, LILAC][index], name=name)
        offset = font(16, True).getlength(name) / 4 + 28
        c.text(x + 14, 430, 100, 40, name, 16, bold=True, anchor="middle")
        c.text(x + offset, 430, 410 - offset, 40, body, 16, anchor="middle")


def topology(c, s, _):
    c.box(48, 90, 864, 330, PANEL, LINE, name=s["host"])
    c.text(64, 98, 400, 24, s["host"], 18, bold=True)
    c.box(560, 97, 336, 28, LIME, name="SaaS")
    c.text(560, 97, 336, 28, s["saas"], 15, bold=True, align="center", anchor="middle")
    c.box(64, 134, 832, 274, WHITE, LINE, name=s["vm"])
    c.text(80, 142, 500, 22, s["vm"], 16, bold=True)
    c.box(80, 172, 800, 176, "FAFBF6", LINE, name="k3s")
    c.text(94, 180, 700, 22, s["paas"], 16, bold=True)
    for index, (budget, name, body) in enumerate(s["guests"]):
        x = 94 + index * 260
        c.box(x, 210, 252, 126, LILAC, name=name)
        c.text(x + 14, 218, 224, 38, budget, 30, bold=True)
        c.text(x + 14, 258, 224, 22, name, 17, bold=True)
        c.text(x + 14, 284, 224, 42, body, 15)
    c.box(80, 358, 800, 38, INK, name="IaaS")
    c.text(94, 358, 772, 38, s["iaas"], 16, WHITE, True, "center", "middle")
    c.box(48, 432, 864, 38, AMBER, name="Limite")
    c.text(64, 432, 832, 38, s["limit"], 17, bold=True, anchor="middle")


def pipeline(c, s, _):
    colors = {"step": PANEL, "store": LILAC, "event": AMBER, "human": LIME}
    w, h, gap = 183, 92, 44
    for index, (kind, name, detail) in enumerate(s["nodes"]):
        row, column = divmod(index, 4)
        x, y = 48 + column * (w + gap), 104 + row * 146
        c.box(x, y, w, h, colors[kind], LINE, name=name)
        c.text(x + 8, y + 18, w - 16, 26, name, 20, bold=True, align="center")
        c.text(x + 8, y + 50, w - 16, 22, detail, 16, align="center")
        if column < 3:
            c.arrow(x + w + 5, y + h / 2, x + w + gap - 5, y + h / 2)
    # Row change, drawn as an elbow of plain lines ending in an arrow.
    top, bottom, right, left = 196, 250, 48 + 3 * (w + gap) + w / 2, 48 + w / 2
    c.box(right - 1, top, 2, 28, INK, shape="rect", name="Liaison")
    c.box(left - 1, top + 26, right - left + 2, 2, INK, shape="rect", name="Liaison")
    c.arrow(left, top + 27, left, bottom - 2)
    for index, (body, kind) in enumerate(s["facts"]):
        x = 48 + index * 438
        c.box(x, 382, 426, 66, LIME if kind == "ok" else AMBER, name="Constat")
        c.text(x + 16, 382, 394, 66, body, 18, bold=True, anchor="middle")


def terraform(c, s, _):
    for index, (value, caption) in enumerate(s["stats"]):
        c.stat(48 + index * 292, 100, 280, 160, value, caption, [LIME, PANEL, PANEL][index], 60)
    for index, (name, body) in enumerate(s["panels"]):
        c.card(48 + index * 438, 284, 426, 140, name, body, AMBER, 24, 20)


def rows(c, s, _):
    with (HERE / s["csv"]).open(encoding="utf-8", newline="") as source:
        records = list(csv.DictReader(source))
    data = [s["header"]] + [[str(i), r["student_id"], r["student_name"], r["status"]]
                            for i, r in enumerate(records, 1)]
    fills = {(i, 3): LIME if r["status"] == "P" else LILAC for i, r in enumerate(records, 1)}
    c.table(48, 100, [66, 112, 262, 60], 44, data, 16, fills, center=(0, 3))
    for index, (name, body) in enumerate(s["cards"]):
        c.card(576, 100 + index * 160, 336, 148, name, body, [LILAC, LIME][index], 25, 21)


def security(c, s, _):
    h = c.image("12-review-error.png", 48, 88, 560, "Revue incomplète bloquée avec 21 erreurs",
                (286, 124, 1376, 371))
    c.box(628, 88, 284, h, ROSE, name=s["stat"][1])
    c.text(644, 94, 252, 62, s["stat"][0], 50, bold=True)
    c.text(644, 160, 252, 48, s["stat"][1], 18)
    for index, (name, items) in enumerate(s["columns"]):
        x = 48 + index * 292
        c.box(x, 236, 280, 232, [LIME, PANEL, AMBER][index], name=name)
        c.text(x + 16, 248, 248, 26, name, 20, bold=True)
        y = 286
        for item in items:
            lines = line_count(item, 18, False, 232)
            c.box(x + 16, y + 8, 7, 7, INK, shape="oval", name="Puce")
            c.text(x + 32, y, 232, lines * 21.6 + 1, item, 18)
            y += lines * 21.6 + 12


def recognition(c, s, _):
    c.text(48, 92, 520, 22, s["caption"], 16, bold=True)
    h = c.image("11-detection-review.png", 48, 120, 520,
                "Visages connu, doublon, inconnu et ambigu, avec des candidats scriptés", (296, 212, 1366, 577))
    for index, (name, body) in enumerate(s["cases"]):
        c.card(48 + index * 176, 120 + h + 16, 168, 104, name, body, PANEL, 18, 16)
    for index, (name, body) in enumerate(s["cards"]):
        c.card(592, 92 + index * 124, 320, 120 if index == 2 else 112, name, body,
               [LIME, LILAC, AMBER][index], 20, 18)


def measures(c, s, _):
    c.table(48, 100, [270, 200, 190, 204], 56, s["table"], 20, {(1, 3): LIME, (2, 3): ROSE})
    for index, (name, body) in enumerate(s["facts"]):
        c.card(48 + index * 292, 296, 280, 134, name, body, PANEL if index < 2 else AMBER, 21, 19)


def tests(c, s, _):
    for index, (value, caption, log) in enumerate(s["stats"]):
        x = 48 + index * 219
        c.box(x, 100, 207, 180, LIME, name=caption)
        c.text(x + 14, 112, 180, 62, value, 50, bold=True)
        c.text(x + 14, 180, 180, 44, caption, 17)
        c.text(x + 14, 248, 180, 18, log, 13, MUTED)
    for index, (name, body) in enumerate(s["panels"]):
        c.card(48 + index * 438, 308, 426, 112, name, body, AMBER, 22, 18)


def readiness(c, s, _):
    c.box(48, 100, 290, 302, ROSE, name="Bilan")
    c.text(64, 156, 258, 90, s["big"][0], 72, bold=True, align="center")
    c.text(64, 256, 258, 56, s["big"][1], 20, align="center")
    for index, (name, body) in enumerate(s["items"]):
        y = 100 + index * 77
        c.box(358, y, 554, 71, PANEL, name=name)
        c.text(378, y, 160, 71, name, 20, bold=True, anchor="middle")
        c.text(548, y, 350, 71, body, 18, anchor="middle")
    c.box(48, 416, 864, 44, AMBER, name="Test partiel")
    c.text(64, 416, 832, 44, s["partial"], 16, anchor="middle")


def closing(c, s, _):
    h = c.image("17-export-success.png", 48, 96, 480, "Export final de la démo synthétique", (40, 0, 1400, 870))
    c.text(48, 96 + h + 8, 480, 22, "Démo locale : export final", 16, bold=True)
    for index, body in enumerate(s["tests"]):
        y = 96 + index * 52
        c.box(556, y, 40, 40, LIME, shape="oval", name="Étape")
        c.text(556, y, 40, 40, str(index + 1), 18, bold=True, align="center", anchor="middle")
        c.text(608, y, 304, 40, body, 18, anchor="middle")
    for index, (name, body) in enumerate(s["panels"]):
        c.card(556, [308, 384][index], 356, [68, 90][index], name, body, [AMBER, PANEL][index], 17, 16)


LAYOUTS = {f.__name__: f for f in (journey, decide, workflow, topology, pipeline, terraform, rows,
                                  security, recognition, measures, tests, readiness, closing)}


def frame(c, s, speaker, number, total, course):
    name, color = TAGS[s["tag"]]
    width = font(12, True).getlength(name) / 4 + 26
    c.text(LEFT, 30, RIGHT - LEFT - width - 16, 38, s["title"], 28, bold=True, anchor="middle", title=True)
    c.box(RIGHT - width, 36, width, 26, color, name="Statut")
    c.text(RIGHT - width, 36, width, 26, name, 12, bold=True, align="center", anchor="middle")
    c.text(LEFT, 482, 864, 16, f"Source : {s['source']}", 12, MUTED)
    c.text(LEFT, 508, 420, 16, course, 12, MUTED)
    c.text(480, 508, 300, 16, f"{speaker['id']} · {speaker['name']}", 12, INK, True)
    c.text(832, 508, 80, 16, f"{number} / {total}", 12, MUTED, align="right")


def load(names_file):
    names = json.loads(names_file.read_text(encoding="utf-8"))
    model = tomllib.loads((HERE / "diapositives.toml").read_text(encoding="utf-8"))
    model["speakers"] = [{"id": key, "name": names[key]["complet"], "role": role}
                         for key, role in model["roles"].items()]
    return model


def export(model, target):
    Canvas.problems.clear()
    speakers = {person["id"]: person for person in model["speakers"]}
    slides = model["slides"]
    if list(dict.fromkeys(s["speaker"] for s in slides)) != list(speakers) or len(speakers) != 5:
        raise ValueError("Expected five speaking slots in R1 to R5 order")
    if len(slides) != 14:
        raise ValueError("Expected 14 slides")
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(WIDTH), Pt(HEIGHT)
    deck.core_properties.title = model["title"]
    deck.core_properties.author = "CIRRUS · Groupe 5"
    deck.core_properties.last_modified_by = "CIRRUS · Groupe 5"
    deck.core_properties.comments = ""
    deck.core_properties.language = "fr-FR"
    for number, s in enumerate(slides, 1):
        speaker = speakers[s["speaker"]]
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        canvas = Canvas(slide, f"Slide {number} ({speaker['name']})")
        try:
            if s["layout"] == "cover":
                cover(canvas, s, model)
                # The title placeholder is created first; lift it above the dark background.
                title = slide.shapes.title._element
                title.getparent().append(title)
            else:
                frame(canvas, s, speaker, number, len(slides), model["course"])
                LAYOUTS[s["layout"]](canvas, s, model)
        except subprocess.CalledProcessError as error:
            detail = error.stderr.decode() if isinstance(error.stderr, bytes) else error.stderr
            canvas.problem(f"the diagram file cannot be read: {(detail or str(error)).strip()}")
        except (PictureError, OSError) as error:
            canvas.problem(f"{error}")
        except (KeyError, IndexError, TypeError, ValueError) as error:
            canvas.problem("the structure of the block changed. Change only the text between the quotes, "
                           f"and keep the same number of items ({type(error).__name__}: {error})")
    target.parent.mkdir(parents=True, exist_ok=True)
    deck.save(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--captures", type=Path, default=HERE / "captures")
    parser.add_argument("--noms", type=Path, default=HERE / "noms.json")
    parser.add_argument("--output", type=Path, default=HERE / "build/CIRRUS-slides-enseignant.pptx")
    args = parser.parse_args()
    Canvas.captures = args.captures
    try:
        content = load(args.noms)
    except tomllib.TOMLDecodeError as error:
        sys.exit(f"diapositives.toml: a quote, a comma or a bracket is wrong: {error}")
    except json.JSONDecodeError as error:
        sys.exit(f"{args.noms.name}: a quote, a comma or a bracket is wrong: {error}")
    except KeyError as error:
        sys.exit(f"diapositives.toml or {args.noms.name}: {error} is missing")
    try:
        export(content, args.output)
    except (KeyError, ValueError) as error:
        sys.exit(f"diapositives.toml: {error}")
    print(f"{args.output.name}: 14 slides")
    if Canvas.missing:
        print("Screenshots not found, shown as grey boxes:", ", ".join(sorted(Canvas.missing)))
    if Canvas.problems:
        sys.exit("\n".join(Canvas.problems))
