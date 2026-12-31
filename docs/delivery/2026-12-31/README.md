# Final report and slides, December 31, 2026

**The documents are in English since December 31. Pull before you edit, and write in English.**
The source files keep their old names, so that your work does not conflict. Only the final files have English names.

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

## Edit, save, see the result

On the GitHub website:

1. Open [this folder on the branch](https://github.com/nine11-tech/CIRRUS/tree/docs/final-delivery-1231/docs/delivery/2026-12-31).
2. Open the file: [RAPPORT-CIRRUS.md](RAPPORT-CIRRUS.md) for the report, or
   [diapositives.toml](diapositives.toml) for the slides.
3. Click the pencil button and change the text.
4. Click **Commit changes**, choose **Commit directly to the `docs/final-delivery-1231` branch**, and commit.
5. Open [Actions, Final report and slides](https://github.com/nine11-tech/CIRRUS/actions/workflows/delivery-docs.yml?query=branch%3Adocs%2Ffinal-delivery-1231)
   and click the first build in the list. It takes a few minutes, or longer when GitHub is busy.
6. At the bottom of the page, under **Artifacts**, download `cirrus-final-files`. You must be signed in to GitHub.

The ZIP has the report (`CIRRUS-report.pdf`), the teacher guide (`TEACHER-GUIDE.pdf`), the PowerPoint
(`CIRRUS-slides.pptx`), and `SLIDES-PREVIEW.pdf`, a quick preview of all slides.

A red build means that something needs a change. The build page says what, for example
"Slide 7 (Khalid): text too long". The files are there too, so you can see the problem.
To build again without a change, open the last build and click **Re-run all jobs**.

On your PC, from the folder of the repository (Linux, or Windows with WSL):

```sh
bash docs/delivery/2026-12-31/construire.sh
```

The files are in `docs/delivery/2026-12-31/build/`. The command uses the tools of your computer, or Docker
if a tool is missing. If it cannot build, it says what to install.

On Windows without WSL, start Docker Desktop, open PowerShell in this folder and run:

```powershell
docker run --rm -v "${PWD}:/docs" $(docker build -q .)
```

## What to edit

| File | What it is |
| --- | --- |
| [RAPPORT-CIRRUS.md](RAPPORT-CIRRUS.md) | The report. Final file: `CIRRUS-report.pdf` |
| [diapositives.toml](diapositives.toml) | The text of the 14 slides, one block per slide. Final file: `CIRRUS-slides.pptx` |
| [GUIDE-ENSEIGNANT.md](GUIDE-ENSEIGNANT.md) | The teacher guide. Final file: `TEACHER-GUIDE.pdf` |
| [LISEZ-MOI.txt](LISEZ-MOI.txt) | The first file the teacher opens in the final ZIP. Final file: `README.txt` |
| [figures](figures) | The diagrams. Edit the `.dot` files: the build draws them again |
| [presence-demo.csv](presence-demo.csv) | The synthetic attendance list on slide 8 |
| [captures.json](captures.json) | The link and the SHA-256 of the screenshots |
| [noms.json](noms.json) | The five names on the slides. Do not add full names here |

In `diapositives.toml`, change only the text between the quotes. Keep the quotes, commas and brackets.
In the report, a line like `[Capture export : ...]` is the place of a screenshot.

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
- Do not commit pictures, PDF or PPTX files. The secret scan refuses them, also after you delete them.

## Use a new picture

The pictures are in a ZIP on the
[pre-release page](https://github.com/nine11-tech/CIRRUS/releases/tag/delivery-captures-2026-12-31).
The build downloads it and checks its SHA-256.

**Only synthetic data. No real person, no private path, no account detail. The page is public.**

To try a picture on your PC, put the PNG file in `docs/delivery/2026-12-31/captures/` and build. Git ignores
this folder.

- To replace a picture, use the same file name and the same size.
- To add a picture to the report, write this on its own line: `[Capture my-picture.png : A short description]`.
- To add a picture to a slide, ask R1. The place of each picture is in the script.

To give it to everyone:

1. Download `cirrus-captures.zip` from the pre-release page. Make a new ZIP with all the old pictures and your
   new one. Give it a new name, for example `cirrus-captures-2.zip`.
2. On the pre-release page, click the pencil button, add your ZIP and click **Update release**. Do not delete or
   replace the old ZIP.
3. Find the SHA-256 next to your ZIP on the page, or run `sha256sum cirrus-captures-2.zip`.
4. Change the link and the SHA-256 in [captures.json](captures.json), and commit.

If the download fails, the build shows grey boxes and a warning. If the SHA-256 is wrong, the build stops.

## Two gaps

The names are marked in red in the report as "TO COMPLETE". The script of R1 refuses the final ZIP while one mark remains,
in English or in French ("À COMPLÉTER"):

1. The full names of the five members. R1 adds them in the final files.
2. The original December 6 Terraform prompts. The report says that they were not found. If you have them, paste the
   real text only. Do not write it again from memory.

R1 puts the full names in `noms-complets.json`, in the same form as `noms.json`. Git ignores this file, and
the build uses it on that computer only.
