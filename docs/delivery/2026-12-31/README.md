# Final report and slides, December 31, 2026

**The report, the teacher guide and the slides are in English, and LaTeX is their only source.** The files are in the folder
[latex](latex).

## Ask for a change

**Write a comment on [pull request 219](https://github.com/nine11-tech/CIRRUS/pull/219). Please do not commit.** R1 makes the
change. Use this format:

> Slide 8: replace "old text" with "new text". Proof: link

- Ask only for changes to your own part.
- Every result needs a proof link.
- If your slides are correct, write "Slides X to Y are OK".

R1 makes the final files when the project work is finished.

## See the files

1. Open [Actions, Final report and slides](https://github.com/nine11-tech/CIRRUS/actions/workflows/delivery-docs.yml?query=branch%3Adocs%2Ffinal-delivery-1231)
   and click the first build in the list.
2. At the bottom of the page, under **Artifacts**, download `cirrus-final-files`. You must be signed in to GitHub.

A red build means that something needs a change. The build page says what, for example
"Slide 7 R2: text or picture too high", or the file and the line of a LaTeX error.

## Build on your PC

From the folder of the repository (Linux, or Windows with WSL), with Docker started:

```sh
bash docs/delivery/2026-12-31/build.sh
```

The files are in `docs/delivery/2026-12-31/build/`: `CIRRUS-report.pdf`, `TEACHER-GUIDE.pdf`, `CIRRUS-slides.pdf`
and `CIRRUS-slides.pptx`.

On Overleaf: make a ZIP of the folder `latex`, choose **New project, Upload project**, and select `slides.tex`,
`report.tex` or `guide.tex` as the main document, with pdfLaTeX. Without the folder `latex/screenshots`, grey boxes take
the place of the pictures. The build on your PC fills this folder.

## What is in the folder

| File | What it is |
| --- | --- |
| [latex/slides](latex/slides) | One file per slide, `slide-01.tex` to `slide-14.tex`, the outline and the last slide |
| [latex/report](latex/report) | One file per section of the report |
| [latex/guide](latex/guide) | One file per part of the teacher guide |
| [latex/figures](latex/figures) | The diagrams, drawn with TikZ |
| [latex/cirrus-style.sty](latex/cirrus-style.sty) | The shared style, with `style-pages.tex` and `style-slides.tex`. Ask R1 before a change |
| [LISEZ-MOI.txt](LISEZ-MOI.txt) | The first file the teacher opens in the final ZIP. Final file: `README.txt` |
| [captures.json](captures.json) | The link and the SHA-256 of the screenshots |

The PowerPoint is made from the PDF, with one picture per slide. Its text changes only in the LaTeX file.

In LaTeX, these characters need a `\` before them: `% & # _ $`. For example, `50\%` and `PR \#218`.

## Who checks what

| Person | Slides | Report |
| --- | --- | --- |
| Khalid | 4 to 7 | Infrastructure and prompts |
| Hamza | 8 and 9 | PostgreSQL and retention |
| Anass | 10 and 11 | Recognition and GDPR |
| Ismail | 12 to 14 | Platform and tests |
| Abderrahmane | 1 to 3 | Everything else |

## Rules

- Every result needs a proof link.
- Never write that the application is deployed, or that it recognizes students, without proof.
- Do not edit the PDF or PPTX by hand. They are rebuilt from the source, so your change would be lost.
- This repository is public. Do not add passwords, private paths, real photos or speaker notes.
- Do not add full names, the name of the teacher or the logos. R1 adds them only in the final files, not in this repository.
- Do not commit pictures, PDF or PPTX files. The secret scan refuses them, also after you delete them.

## Use a new picture (R1)

To ask for a new picture, write a comment on pull request 219.

The pictures are in a ZIP on the
[pre-release page](https://github.com/nine11-tech/CIRRUS/releases/tag/delivery-captures-2026-12-31).
The build downloads it, checks its SHA-256 and puts the pictures in `latex/screenshots/`.

**Only synthetic data. No real person, no private path, no account detail. The page is public.**

To try a picture on your PC, put the PNG file in `docs/delivery/2026-12-31/captures/` and build. Git ignores
this folder. In a LaTeX file, write `\screenshot[width=60mm]{my-picture}{0 0 1440 1000}`. The four numbers are the part
to show, in pixels: left, bottom, right, top.

To give it to everyone:

1. Download `cirrus-captures.zip` from the pre-release page. Make a new ZIP with all the old pictures and your
   new one. Give it a new name, for example `cirrus-captures-2.zip`.
2. On the pre-release page, click the pencil button, add your ZIP and click **Update release**. Do not delete or
   replace the old ZIP.
3. Find the SHA-256 next to your ZIP on the page, or run `sha256sum cirrus-captures-2.zip`.
4. Change the link and the SHA-256 in [captures.json](captures.json), and commit.

If the download fails, the build shows grey boxes and a warning. If the SHA-256 is wrong, the build stops.

## Two gaps

1. The public files do not show the full names, the school, the university, the supervisor or the logos. They show
   "not in the public version". R1 adds them in the final files. The script of R1 refuses the final ZIP while one of
   these texts remains, or a mark "TO COMPLETE" or "À COMPLÉTER".
2. The original December 6 Terraform prompts. The report says that they were not found. If you have them, paste the
   real text only. Do not write it again from memory.

R1 keeps the private data in files that Git ignores: `noms-complets.json` for the names, `latex/private.tex` for the
school, the university and the supervisor (see [private-example.tex](latex/private-example.tex)), and
`latex/logos/banner.png` for the logo.
