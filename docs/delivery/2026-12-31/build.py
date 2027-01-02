"""Build the report, the guide, the slides and the architecture diagram from latex/ into build/.

Started by build.sh. Every document is built, even when another one fails, so one build shows all
the problems. Exit 0 = all good, 1 = something to fix.

The screenshots come from the ZIP named in captures.json. Its SHA-256 must be right, or the build
stops. Without a connection the build goes on with grey boxes and a warning. A picture in the
local folder captures/ replaces the picture with the same name.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
LATEX = HERE / "latex"
BUILD = HERE / "build"
NAMES = HERE / "noms-complets.json"  # ignored by Git, only on the computer of R1
MAX_BYTES = 50 * 1024 * 1024
DOCUMENTS = {"report": "CIRRUS-report.pdf", "guide": "TEACHER-GUIDE.pdf", "slides": "CIRRUS-slides.pdf",
             "architecture": "CIRRUS-architecture.pdf"}
SLIDE_PAGES = 17  # slides 1 to 14, the outline, the last slide and the backup slide
SPECIAL = {"\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
           **{c: "\\" + c for c in "&%$#_{}"}}


def download(source):
    """Return the checked ZIP, or None when it cannot be downloaded. A wrong SHA-256 stops the build."""
    saved = BUILD / "captures.zip"
    if saved.is_file() and hashlib.sha256(saved.read_bytes()).hexdigest() == source["sha256"]:
        return saved.read_bytes()
    try:
        with urllib.request.urlopen(source["url"], timeout=60) as answer:
            data = answer.read(MAX_BYTES + 1)
    except OSError as error:
        print(f"Download failed: {error}")
        return None
    found = hashlib.sha256(data).hexdigest()
    if found != source["sha256"]:
        sys.exit("STOP: the SHA-256 of the screenshots ZIP is wrong. Nothing was built.\n"
                 f"- captures.json says: {source['sha256']}\n- the downloaded file has: {found}\n"
                 "Check the link and the SHA-256 in captures.json.")
    saved.write_bytes(data)
    return data


def prepare_screenshots():
    """Fill latex/screenshots with the downloaded pictures, then the local ones. Return the warnings."""
    folder, warnings = LATEX / "screenshots", []
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    try:
        source = json.loads((HERE / "captures.json").read_text(encoding="utf-8"))
        allowed = source["url"].startswith("https://") and len(source["sha256"]) == 64
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        sys.exit(f"captures.json: a quote, a comma or a line is wrong: {error}")
    if not allowed:
        sys.exit("captures.json: the link must start with https:// and the SHA-256 must have 64 characters")
    data = download(source)
    if data is None:
        warnings.append("the screenshots could not be downloaded. Grey boxes take their place. "
                        "Check the connection and build again. Do not send these files to the teacher.")
    else:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for name in archive.namelist():
                    if name.endswith(".png"):
                        (folder / PurePosixPath(name).name).write_bytes(archive.read(name))
        except zipfile.BadZipFile:
            sys.exit("captures.json: the link does not give a ZIP file")
    for picture in sorted((HERE / "captures").glob("*.png")):
        shutil.copyfile(picture, folder / picture.name)
        print("Picture from your folder captures/:", picture.name)
    return warnings


def prepare_names():
    """Write latex/private-names.tex from noms-complets.json, or remove an old one."""
    target = LATEX / "private-names.tex"
    if not NAMES.is_file():
        target.unlink(missing_ok=True)
        return
    names = json.loads(NAMES.read_text(encoding="utf-8"))
    lines = ["% Written by build.py from noms-complets.json. Private: never commit this file."]
    for number in range(1, 6):
        name = "".join(SPECIAL.get(c, c) for c in names[f"R{number}"]["complet"])
        lines.append(f"\\setname{{{number}}}{{{name}}}")
    target.write_text("\n".join([*lines, "\\allnamestrue", ""]), encoding="utf-8")


def compile_document(name):
    """Run pdfLaTeX three times. Return the problems, with the slide or the file to change."""
    folder = BUILD / "tex" / name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    command = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error",
               "-no-shell-escape", f"-output-directory={folder}", f"{name}.tex"]
    environment = {**os.environ, "max_print_line": "2000"}
    for _ in range(3):
        result = subprocess.run(command, cwd=LATEX, capture_output=True, check=False, env=environment)
        log = result.stdout.decode("utf-8", "replace")
        if result.returncode:
            errors = re.findall(r"(?m)^(?:\./)?([\w/.-]+:\d+: .+)$", log)
            return [f"{name}: {errors[0] if errors else 'LaTeX stopped, see build/tex/' + name}"]
    problems, slide = [], ""
    for line in log.splitlines():
        if found := re.match(r"CIRRUS-SLIDE (.+)", line):
            slide = f"Slide {found[1]}: "
        elif found := re.match(r"Overfull \\(.)box \(([\d.]+)pt too (\w+)\)", line):
            if float(found[2]) > 3:
                problems.append(f"{name}: {slide}text or picture too {found[3]} ({found[2]} pt). Use a shorter text.")
        elif found := re.match(r"CIRRUS-MISSING-PICTURE (.+)", line):
            problems.append(f"{name}: {slide}WARNING screenshot not found: {found[1]}")
        elif re.search(r"Warning: .*undefined|Missing character", line):
            problems.append(f"{name}: {slide}{line}")
    shutil.copyfile(folder / f"{name}.pdf", BUILD / DOCUMENTS[name])
    return problems


def make_powerpoint():
    """Make the PowerPoint: one full-slide picture per page of the PDF, and no notes."""
    from pptx import Presentation
    from pptx.util import Mm

    folder = BUILD / "tex" / "slides"
    subprocess.run(["pdftoppm", "-png", "-r", "400", BUILD / DOCUMENTS["slides"], folder / "page"], check=True)
    pictures = sorted(folder.glob("page-*.png"))
    deck = Presentation()
    deck.slide_width, deck.slide_height = Mm(320), Mm(180)
    properties = deck.core_properties
    properties.title, properties.author, properties.last_modified_by = "CIRRUS", "Group 5", "Group 5"
    properties.comments = ""
    for old in properties._element.findall("{http://purl.org/dc/terms/}*"):  # template dates
        properties._element.remove(old)
    for number, picture in enumerate(pictures, 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        shape = slide.shapes.add_picture(str(picture), 0, 0, deck.slide_width, deck.slide_height)
        shape._element.nvPicPr.cNvPr.set("descr", f"Page {number} of CIRRUS-slides.pdf, which has the full text")
    deck.save(BUILD / "CIRRUS-slides.pptx")
    return [] if len(pictures) == SLIDE_PAGES else [
        f"slides: {len(pictures)} pages instead of {SLIDE_PAGES}"]


def github(kind, messages):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        for message in messages:
            print(f"::{kind}::" + message.replace("%", "%25").replace("\n", " "))


def main():
    BUILD.mkdir(exist_ok=True)
    for old in [*BUILD.glob("*.pdf"), *BUILD.glob("*.pptx"), *BUILD.glob("*.svg")]:
        old.unlink()
    warnings = prepare_screenshots()
    prepare_names()
    with ThreadPoolExecutor() as pool:
        found = [line for lines in pool.map(compile_document, DOCUMENTS) for line in lines]
    if (BUILD / DOCUMENTS["slides"]).is_file():
        found += make_powerpoint()
    if (BUILD / DOCUMENTS["architecture"]).is_file():
        subprocess.run(["pdftocairo", "-svg", BUILD / DOCUMENTS["architecture"], BUILD / "CIRRUS-architecture.svg"], check=True)
    warnings += [line for line in dict.fromkeys(found) if "WARNING" in line]
    problems = [line for line in dict.fromkeys(found) if "WARNING" not in line]
    lines = []
    for target in [*DOCUMENTS.values(), "CIRRUS-slides.pptx", "CIRRUS-architecture.svg"]:
        file = BUILD / target
        if not file.is_file():
            lines.append(f"{target}: not built")
        elif target.endswith(".pdf"):
            info = subprocess.run(["pdfinfo", file], capture_output=True, text=True, check=True).stdout
            lines.append(f"{target}: {re.search(r'Pages: +([0-9]+)', info)[1]} pages")
        else:
            lines.append(f"{target}: {file.stat().st_size / 1e6:.1f} MB")
    print("\n".join(lines))
    print("\nFiles in", os.environ.get("CIRRUS_BUILD_DIR", BUILD))
    for title, items in (("WARNING", warnings), ("PROBLEMS TO FIX", problems)):
        if items:
            print(f"\n{title} ({len(items)}):")
            print("\n".join(f"- {line}" for line in items))
    if not problems:
        print("\nOK: the files are built." if not warnings else "\nThe files are built, but read the warning.")
    github("warning", warnings)
    github("error", problems)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("## " + ("Problems to fix" if problems else "Warning" if warnings else "Build OK") + "\n\n"
                          + "".join(f"- {line}\n" for line in problems + warnings + lines)
                          + "\nThe files are below, under **Artifacts**.\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
