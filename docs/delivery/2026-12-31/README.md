# Final report and slides, December 31, 2026

This folder has the source of the report, the teacher guide and the slides. The content is in French.

| File | What it is |
| --- | --- |
| [RAPPORT-CIRRUS.md](RAPPORT-CIRRUS.md) | The report |
| [diapositives.toml](diapositives.toml) | The text of the 14 slides, one block per slide |
| [GUIDE-ENSEIGNANT.md](GUIDE-ENSEIGNANT.md) | The teacher guide |
| [LISEZ-MOI.txt](LISEZ-MOI.txt) | The first file the teacher opens in the final ZIP |
| [noms.json](noms.json) | The five names on the slides |
| [figures](figures) | The diagrams. The `.dot` files are the source |
| [presence-demo.csv](presence-demo.csv) | The synthetic attendance list on slide 8 |
| [exporter_pdf.py](exporter_pdf.py), [exporter_diapositives.py](exporter_diapositives.py) | The scripts that build the PDF and PPTX files |

The PDF, the PPTX and the screenshots are not here. The secret scan of this repository refuses every
binary file. R1 keeps the screenshots and builds the final files.

## Edit on the GitHub website

1. Open the file on the branch
   [docs/final-delivery-1231](https://github.com/nine11-tech/CIRRUS/tree/docs/final-delivery-1231/docs/delivery/2026-12-31).
2. Click the pencil button.
3. Change the text.
4. Click **Commit changes** and choose to commit to the same branch, `docs/final-delivery-1231`.

In `diapositives.toml`, change only the text between the quotes. Keep the quotes, commas and brackets.
In the report, a line like `[Capture export : ...]` is the place of a screenshot. Keep `Capture export`.

## Who checks what

| Person | Slides | Report |
| --- | --- | --- |
| Khalid | 4 to 7 | Infrastructure and prompts |
| Hamza | 8 and 9 | PostgreSQL and retention |
| Anass | 10 and 11 | Recognition and GDPR |
| Ismail | 12 to 14 | Platform and tests |
| Abderrahman | 1 to 3 | Everything else |

## Rules

- Everyone may change anything.
- Every result needs a proof. Add the link.
- Never write that the application is deployed, or that it recognizes students, without proof.
- Do not edit the PDF or PPTX by hand. They are rebuilt from the source, so your change would be lost.
- This repository is public. Do not add passwords, private paths, real photos or speaker notes.
- Do not add full names. R1 adds them only in the final files, not in this repository.

## Two gaps

They are marked in red in the report as "À COMPLÉTER":

1. The full names of the five members. R1 adds them in the final files.
2. The original December 6 Terraform prompts. Paste the real text only. Do not write it again from memory.

## Rebuild the files

You need Linux or WSL with Python 3.12 or newer. Install the tools once:

```sh
sudo apt install python3-venv graphviz fontconfig fonts-liberation libpango-1.0-0 libpangoft2-1.0-0
python3 -m venv ~/cirrus-docs
~/cirrus-docs/bin/python -m pip install python-pptx==1.0.2 Pillow==12.0.0 Markdown==3.10 weasyprint==70.0
```

Then build from this folder:

```sh
cd docs/delivery/2026-12-31
~/cirrus-docs/bin/python -B exporter_pdf.py rapport
~/cirrus-docs/bin/python -B exporter_pdf.py guide
~/cirrus-docs/bin/python -B exporter_diapositives.py
```

The new files are in `build/`, which Git ignores. A missing screenshot becomes a grey box. If a slide
text is too long, the script stops and shows it.

R1 builds the final files with two more options. Both files stay outside the repository:

```sh
~/cirrus-docs/bin/python -B exporter_pdf.py rapport --captures SCREENSHOTS --noms FULL-NAMES.json
~/cirrus-docs/bin/python -B exporter_diapositives.py --captures SCREENSHOTS --noms FULL-NAMES.json
```
