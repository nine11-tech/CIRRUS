# apps/web

S01-12 contains a synthetic teacher attendance replay. The browser starts
the local MSW worker before showing sign-in.

## Run the teacher replay

With the reviewed dependencies installed under Node.js 24.21.0 and npm 12.2.0,
run `npm run dev` from this directory and open `http://127.0.0.1:5173`.
Choose **Synthetic teacher**, then the permitted module and official session.
Select **Mixed detections** and advance processing twice. Resolve each flagged
detection, enter a reasoned decision for every student, and confirm each absence
individually. Review the summary, confirm finalization, then download the CSV.
**Reset demo** clears the synthetic session and returns to sign-in.

Use `npm run typecheck`, `npm run test:unit`, and `npm run build` for local
checks. To use the existing system Chromium with the configured sandbox, run
`CIRRUS_CHROMIUM_PATH=/usr/bin/chromium npm run test:e2e`.
The browser test compares the actual download to the golden CSV. The
scripted review and golden output are test inputs only.

## Future optimization

The Step 5E build reported a 645.01 kB minified JavaScript chunk (230.92 kB
gzipped), above Vite’s 500 kB warning threshold. Measure the replay bundle and
evaluate splitting the mock bootstrap or attendance feature in a later change.

## S01-12 UX design

The [storyboard](s01-12/storyboard.md) walks through the teacher replay and the
read-only administrator journey using the merged S01-02 synthetic fixtures.

- [Teacher journey wireframe](s01-12/wireframes/teacher-journey.svg)
- [Administrator journey wireframe](s01-12/wireframes/admin-journey.svg)
- [Error states wireframe](s01-12/wireframes/error-states.svg)

These editable SVGs and the storyboard document the design for AC2. The
teacher replay and its browser specification cover the AC1 implementation.
Record executed verification separately.
