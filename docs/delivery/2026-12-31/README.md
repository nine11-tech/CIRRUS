# Final report and slides

**The report, the teacher guide and the slides are in English, and LaTeX is their only source.** The files are in the folder
[latex](latex).

## Team rule

**Everyone commits directly to the branch `docs/final-delivery-1231`.** No new branch, no new pull request and no review.

- Always pull before you change something, and keep the commits of the others.
- Never force push. If `git push` is refused, run `git pull --rebase` and push again.
- If two people change the same line, keep both ideas.
- Change your own part. For another part, ask its owner first.

R1 makes the final files when the project work is finished.

## Change one slide

On the GitHub website:

1. Open [latex/slides](https://github.com/nine11-tech/CIRRUS/tree/docs/final-delivery-1231/docs/delivery/2026-12-31/latex/slides)
   and choose your slide, for example `slide-07.tex`. The owner is on the first line.
2. Click the pencil button and change the text between the braces `{ }`. Keep the braces and the commands that
   start with `\`.
3. Click **Commit changes**, choose **Commit directly to the `docs/final-delivery-1231` branch**, and commit.
4. Look at the result: see "See the files" below.

The report works the same way: one file per section in [latex/report](latex/report).

On a PC:

```sh
git switch docs/final-delivery-1231
git pull --rebase
# edit the files, then:
git add docs/delivery/2026-12-31
git commit -m "Say what you changed"
git pull --rebase
git push
```

In LaTeX, these characters need a `\` before them: `% & # _ $`. For example, `50\%` and `PR \#218`.

## Or write a comment

You can also write a comment on [pull request 219](https://github.com/nine11-tech/CIRRUS/pull/219), and R1 makes the change:

> Slide 8: replace "old text" with "new text". Proof: link

If your slides are correct, write "Slides X to Y are OK".

## See the files

1. Open [Actions, Final report and slides](https://github.com/nine11-tech/CIRRUS/actions/workflows/delivery-docs.yml?query=branch%3Adocs%2Ffinal-delivery-1231)
   and click the first build in the list.
2. At the bottom of the page, under **Artifacts**, download `cirrus-final-files`. You must be signed in to GitHub.

A red build means that something needs a change. The build page says what, for example
"Slide 7 R2: text or picture too high", or the file and the line of a LaTeX error.
If you cannot fix it, write a comment on pull request 219.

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
| [latex/slides](latex/slides) | One file per slide, `slide-01.tex` to `slide-14.tex`, the outline, the last slide and the backup slide |
| [latex/report](latex/report) | One file per section of the report |
| [latex/guide](latex/guide) | One file per part of the teacher guide |
| [latex/figures](latex/figures) | The diagrams, drawn with TikZ |
| [latex/architecture.tex](latex/architecture.tex) | Diagram of the installed version Y. Sources: [architecture-sources.md](architecture-sources.md) |
| [latex/cirrus-style.sty](latex/cirrus-style.sty) | The shared style, with `style-pages.tex` and `style-slides.tex`. Ask R1 before a change |
| [LISEZ-MOI.txt](LISEZ-MOI.txt) | The first file the teacher opens in the final ZIP. Final file: `README.txt` |
| [captures.json](captures.json) | The link and the SHA-256 of the screenshots |

The PowerPoint is made from the PDF, with one picture per slide. Its text changes only in the LaTeX file.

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

1. Download the newest ZIP from the pre-release page. Make a new ZIP with all the old pictures and your
   new one. Give it a new name, for example `cirrus-captures-3.zip`.
2. On the pre-release page, click the pencil button, add your ZIP and click **Update release**. Do not delete or
   replace the old ZIP.
3. Find the SHA-256 next to your ZIP on the page, or run `sha256sum cirrus-captures-3.zip`.
4. Change the link and the SHA-256 in [captures.json](captures.json), and commit.

If the download fails, the build shows grey boxes and a warning. If the SHA-256 is wrong, the build stops.

## Two gaps

1. The public files do not show the full names, the school, the university, the supervisor or the logos. They show
   "not in the public version". R1 adds them in the final files. The script of R1 refuses the final ZIP while one of
   these texts remains, or a mark "TO COMPLETE" or "À COMPLÉTER".
2. The Terraform inputs are recorded in merged PR #139 and the report appendix. The goal and some
   answers are operator-reported from private session records; the deployment prompt and the storage/apply values
   also have committed evidence. Reviewers must accept that provenance limitation on #75. Do not reconstruct prompts.

R1 keeps the private data in files that Git ignores: `noms-complets.json` for the names, `latex/private.tex` for the
school, the university and the supervisor (see [private-example.tex](latex/private-example.tex)), and
`latex/logos/banner.png` for the logo.
