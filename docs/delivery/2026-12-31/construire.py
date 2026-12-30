"""Build the report, the guide, the slides and the slide preview in build/.

Started by construire.sh, which finds or installs the tools. Every step runs, even when an
earlier one fails, so one build shows all the problems. Exit 0 = all good, 1 = something to fix.

The screenshots come from the ZIP named in captures.json. Its SHA-256 must be right, or the build
stops. Without a connection the build goes on with grey boxes and a warning. A picture in the
local folder captures/ replaces the picture with the same name.
"""

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
NAMES = HERE / "noms-complets.json"  # ignored by Git, only on the computer of R1
BUILD = HERE / "build"
MAX_BYTES = 50 * 1024 * 1024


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


def prepare_captures():
    """Fill build/captures with the downloaded pictures, then the local ones. Return the warnings."""
    folder, warnings = BUILD / "captures", []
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
    local = sorted((HERE / "captures").glob("*.png"))
    for picture in local:
        shutil.copyfile(picture, folder / picture.name)
    if local:
        print("Pictures from your folder captures/:", ", ".join(p.name for p in local))
    return warnings


def github(kind, messages):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        for message in messages:
            print(f"::{kind}::" + message.replace("%", "%25").replace("\n", " "))


def main():
    BUILD.mkdir(exist_ok=True)
    for old in [*BUILD.glob("*.pdf"), *BUILD.glob("*.pptx")]:
        old.unlink()
    warnings = prepare_captures()
    captures = ["--captures", str(BUILD / "captures")]
    names = ["--noms", str(NAMES)] if NAMES.is_file() else []
    steps = {
        "RAPPORT-CIRRUS.pdf": ["exporter_pdf.py", "rapport", *captures, *names],
        "GUIDE-ENSEIGNANT.pdf": ["exporter_pdf.py", "guide", *captures],
        "CIRRUS-slides-enseignant.pptx": ["exporter_diapositives.py", *captures, *names],
        "APERCU-DIAPOSITIVES.pdf": ["apercu.py"],
    }
    problems, lines = [], []
    for target, command in steps.items():
        if target.startswith("APERCU") and not (BUILD / "CIRRUS-slides-enseignant.pptx").is_file():
            problems.append(f"{target}: not built, because the slides were not built")
            continue
        result = subprocess.run([sys.executable, "-B", *command], cwd=HERE, capture_output=True, text=True, check=False)
        lines += result.stdout.splitlines()
        if result.returncode:
            found = result.stderr.strip().splitlines() or ["no message"]
            # A Python traceback means an unexpected problem: its last line is enough here.
            if any(line.startswith("Traceback") for line in found):
                print(result.stderr, file=sys.stderr)
                found = [f"{target}: unexpected problem: {found[-1]}"]
            problems += found
    print("\n".join(lines))
    print("\nFiles in", os.environ.get("CIRRUS_BUILD_DIR", BUILD))
    warnings += [line for line in dict.fromkeys(lines) if line.startswith("Screenshots not found")]
    for title, found in (("WARNING", warnings), ("PROBLEMS TO FIX", problems)):
        if found:
            print(f"\n{title} ({len(found)}):")
            print("\n".join(f"- {line}" for line in found))
    if not problems:
        print("\nOK: the files are built." if not warnings else "\nThe files are built, but read the warning.")
    github("warning", warnings)
    github("error", problems)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("## " + ("Problems to fix" if problems else "Warning" if warnings else "Build OK") + "\n\n"
                          + "".join(f"- {line}\n" for line in problems + warnings or lines)
                          + "\nThe files are below, under **Artifacts**.\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
