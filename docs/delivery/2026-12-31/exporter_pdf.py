"""Fabrique build/RAPPORT-CIRRUS.pdf ou build/GUIDE-ENSEIGNANT.pdf depuis le Markdown.

    python3 -B exporter_pdf.py {rapport|guide} [--captures DOSSIER] [--noms FICHIER]

Les captures d'ecran ne sont pas dans Git. Sans elles, un cadre gris prend leur place.
--noms : met les noms complets dans le tableau de l'equipe et retire la ligne rouge sur les noms.
"""
import argparse
import base64
import io
import json
import re
from pathlib import Path
from urllib.parse import urlparse, unquote
import markdown
from PIL import Image
import weasyprint

D = Path(__file__).resolve().parent
DOCS = {'rapport': ('RAPPORT-CIRRUS', 'Rapport de mini-projet'), 'guide': ('GUIDE-ENSEIGNANT', 'Guide de l’enseignant')}
# Nom dans le texte : (fichier, zone gardee)
CAPTURES = {
    'export': ('17-export-success.png', (0, 0, 1440, 880)),
    'finalisation': ('14-finalization.png', (0, 0, 1440, 620)),
    'guide-liste': ('05-session-roster.png', (0, 0, 1440, 730)),
    'guide-photo': ('08b-selected-file.png', (0, 0, 1440, 650)),
    'guide-revue': ('11-detection-review.png', (0, 0, 1440, 1461)),
    'guide-finalisation': ('15-finalization-dialog.png', (440, 350, 1000, 650)),
}
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('document', choices=DOCS)
parser.add_argument('--captures', type=Path, default=D / 'captures')
parser.add_argument('--noms', type=Path)
args = parser.parse_args()
name, label = DOCS[args.document]
missing = []


def capture(match):
    key, caption = match.groups()
    file, zone = CAPTURES[key]
    if not (args.captures / file).is_file():
        missing.append(file)
        return f'<div class="absente">Capture {key}<br>{caption}</div>'
    data = io.BytesIO()
    with Image.open(args.captures / file) as picture:
        picture.convert('RGB').crop(zone).save(data, 'PNG')
    return f'<img class="{key}" alt="{caption}" src="data:image/png;base64,{base64.b64encode(data.getvalue()).decode()}">'


CSS = """
@page{size:A4;margin:21mm 19mm 19mm;
@top-left{content:'CIRRUS  ·  Groupe 5';font:bold 8.5pt 'Liberation Sans';color:#385444}
@top-right{content:'Démonstration synthétique  ·  31 décembre 2026';font:8.5pt 'Liberation Sans';color:#385444}
@bottom-left{content:'LABEL';font:8.5pt 'Liberation Sans';color:#456150}
@bottom-right{content:counter(page) ' / ' counter(pages);font:9pt 'Liberation Sans'}}
html{lang:fr}
body{font:10.5pt/1.42 'Liberation Sans';color:#1c312c;margin:0}
section.new{break-before:page}
h1{font-size:32pt;letter-spacing:3pt;margin:0 0 1mm;color:#142f28}
h2{font-size:18pt;line-height:1.2;margin:6mm 0 3mm;color:#142f28;break-after:avoid}
section>h2:first-child{margin-top:0}h1+p+h2{margin-top:3mm}
h3{font-size:12.5pt;margin:5mm 0 1.5mm;color:#20433b;break-after:avoid}
p{margin:2mm 0;orphans:3;widows:3}
img{display:block;max-width:100%;max-height:56mm;margin:3mm auto;border:1px solid #d3dfcd}
img[src$=".svg"]{border:0;max-height:none;width:100%}
img[src*="schema"]{width:82%}img.guide-revue{max-height:96mm}img.guide-finalisation{max-height:48mm}
table{border-collapse:collapse;width:100%;font-size:9.5pt;line-height:1.34;margin:3mm 0}
thead{display:table-header-group}tr{break-inside:avoid}
th{background:#20433b;text-align:left}th,th a{color:white!important}
td,th{padding:1.7mm 2.2mm;vertical-align:top;border-bottom:1px solid #ced9cf}
td:first-child{width:27%;font-weight:bold}tr:nth-child(even) td{background:#f1f6ed}
a{color:#1f6047;text-decoration:underline}
ol,ul{padding-left:6mm;margin:2mm 0}li{margin:1.2mm 0}
code{font:9pt 'Liberation Mono';overflow-wrap:anywhere}
pre{white-space:pre-wrap;background:#f2f6eb;margin:0 0 2.5mm;padding:2mm 3mm;break-inside:avoid;line-height:1.25}
p:has(+pre){margin:2mm 0 1mm;break-after:avoid}
p:has(+table),p:has(+ul),p:has(+ol){break-after:avoid}
em{color:#456150}
.absente{background:#d9ddd2;color:#4b5147;text-align:center;padding:16mm 5mm;margin:3mm 0}
table.petit{break-inside:avoid}
table.large td:first-child{width:42%;font-weight:normal}
""".replace('LABEL', label)
text = (D / f'{name}.md').read_text(encoding='utf-8')
if args.noms:
    names = json.loads(args.noms.read_text(encoding='utf-8'))
    text = re.sub(r'(?m)^\| (R[1-5]) · [^|]+ \|', lambda m: f"| {m[1]} · {names[m[1]]['complet']} |", text)
    text = re.sub(r'(?m)^<strong[^>]*>À COMPLÉTER</strong> : noms complets.*\n', '', text)
parts = []
for i, part in enumerate(re.split(r'\n---\n', text)):
    html = markdown.markdown(re.sub(r'(?m)^\[Capture ([\w-]+) : (.*)\]$', capture, part), extensions=['tables', 'fenced_code', 'sane_lists'])
    html = html.replace('<table>\n<thead>\n<tr>\n<th>Difficulté', '<table class="large">\n<thead>\n<tr>\n<th>Difficulté')
    html = re.sub(r'<table>.*?</table>', lambda m: m[0].replace('<table>', '<table class="petit">', 1) if m[0].count('<tr>') <= 8 else m[0], html, flags=re.S)
    parts.append(f'<section class="{"new" if i else ""}">{html}</section>')
doc_html = f'<!doctype html><html lang="fr"><meta charset="utf-8"><title>CIRRUS · {label}</title><style>{CSS}</style>' + ''.join(parts)
for u in re.findall(r'src="([^"]+)"', doc_html):
    if not u.startswith('data:image/png;base64,') and not (
            not urlparse(u).scheme and (D / unquote(u)).resolve().is_relative_to(D)):
        raise SystemExit(f'Image refusee : {u}')
for u in re.findall(r'href="([^"]+)"', doc_html):
    if not u.startswith('https://github.com/nine11-tech/CIRRUS/'):
        raise SystemExit(f'Lien refuse : {u}')
doc = weasyprint.HTML(string=doc_html, base_url=str(D) + '/').render()
(D / 'build').mkdir(exist_ok=True)
doc.write_pdf(D / f'build/{name}.pdf')
print(f'build/{name}.pdf', len(doc.pages), 'pages')
if missing:
    print('Captures absentes, remplacees par un cadre gris :', ', '.join(missing))
