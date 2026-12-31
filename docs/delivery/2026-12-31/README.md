# Final report and slides, December 31, 2026

**The documents are in English since December 31. Pull before you edit, and write in English.**
**The report, the guide and the slides are now LaTeX files, in the folder [latex](latex).** The old Markdown and TOML files are gone.

## Ask for a change today

Write a comment on [pull request 219](https://github.com/nine11-tech/CIRRUS/pull/219): the slide or the section, the old text and
the new text. R1 makes the change. You can also change the file yourself:

## Team rule

**Everyone commits directly to the branch `docs/final-delivery-1231`.**

- No new branch, no new pull request and no review for text changes.
- On the GitHub website, choose **Commit directly to the `docs/final-delivery-1231` branch**.
- On a PC:

  ```sh
  git switch docs/final-delivery-1231
  git pull --rebase
  # edit the files, then:
  git add docs/delivery/2026-12-31
  git commit -m "Say what you changed"
  git push
  ```

- Never force push.
- If `git push` is refused, run `git pull --rebase` and push again.
- If two people change the same line, pull again and keep both ideas.

Make your changes before **16:00 on December 31**. After that, R1 builds the final files.

## Change one slide

On the GitHub website:

1. Open [latex/slides](latex/slides) and choose your slide, for example `slide-07.tex`. The owner is on the first line.
2. Click the pencil button and change the text between the braces `{ }`. Keep the braces and the commands that
   start with `\`.
3. Click **Commit changes**, choose **Commit directly to the `docs/final-delivery-1231` branch**, and commit.
4. Open [Actions, Final report and slides](https://github.com/nine11-tech/CIRRUS/actions/workflows/delivery-docs.yml?query=branch%3Adocs%2Ffinal-delivery-1231)
   and click the first build in the list. It takes a few minutes, or longer when GitHub is busy.
5. At the bottom of the page, under **Artifacts**, download `cirrus-final-files`. You must be signed in to GitHub.

The report works the same way: one file per section in [latex/report](latex/report).

In LaTeX, these characters need a `\` before them: `% & # _ $`. For example, write `50\%` and `PR \#218`.

A red build means that something needs a change. The build page says what, for example
"Slide 7 R2: text or picture too high", or the file and the line of a LaTeX error. To build again without
a change, open the last build and click **Re-run all jobs**.

## Build on your PC

From the folder of the repository (Linux, or Windows with WSL), with Docker started:

```sh
bash docs/delivery/2026-12-31/build.sh
```

The files are in `docs/delivery/2026-12-31/build/`: `CIRRUS-report.pdf`, `TEACHER-GUIDE.pdf`, `CIRRUS-slides.pdf`
and `CIRRUS-slides.pptx`. With LaTeX on your PC, `build.sh --local` is quicker, but the versions are not pinned.

On Windows without WSL, start Docker Desktop, open PowerShell in this folder and run:

```powershell
docker run --rm -v "${PWD}:/docs" $(docker build -q .)
```

On Overleaf: make a ZIP of the folder `latex`, choose **New project, Upload project**, and select `slides.tex`,
`report.tex` or `guide.tex` as the main document, with pdfLaTeX. Without the folder `latex/screenshots`, grey boxes take
the place of the pictures. The build on your PC fills this folder.

## What to edit

| File | What it is |
| --- | --- |
| [latex/slides](latex/slides) | One file per slide, `slide-01.tex` to `slide-14.tex`, the outline and the last slide |
| [latex/report](latex/report) | One file per section of the report |
| [latex/guide](latex/guide) | One file per part of the teacher guide |
| [latex/figures](latex/figures) | The diagrams, drawn with TikZ |
| [latex/cirrus-style.sty](latex/cirrus-style.sty) | The shared style, with `style-pages.tex` and `style-slides.tex`. Ask R1 before a change |
| [LISEZ-MOI.txt](LISEZ-MOI.txt) | The first file the teacher opens in the final ZIP. Final file: `README.txt` |
| [captures.json](captures.json) | The link and the SHA-256 of the screenshots |

The PowerPoint is made from the PDF, with one picture per slide. Do not change the text in PowerPoint: change the LaTeX file.

## Who checks what

| Person | Slides | Report |
| --- | --- | --- |
| Khalid | 4 to 7 | Infrastructure and prompts |
| Hamza | 8 and 9 | PostgreSQL and retention |
| Anass | 10 and 11 | Recognition and GDPR |
| Ismail | 12 to 14 | Platform and tests |
| Abderrahmane | 1 to 3 | Everything else |

## Rules

- Everyone may change anything.
- Every result needs a proof. Add the link.
- Never write that the application is deployed, or that it recognizes students, without proof.
- Do not edit the PDF or PPTX by hand. They are rebuilt from the source, so your change would be lost.
- This repository is public. Do not add passwords, private paths, real photos or speaker notes.
- Do not add full names, the name of the teacher or the logos. R1 adds them only in the final files, not in this repository.
- Do not commit pictures, PDF or PPTX files. The secret scan refuses them, also after you delete them.

## Use a new picture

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
`latex/logos/university.png` and `latex/logos/school.png`.
