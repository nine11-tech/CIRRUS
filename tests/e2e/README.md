# End-to-end verification

The synthetic teacher replay runs with Chromium and local MSW fixtures. Start
with the [frontend onboarding guide](../../apps/web/README.md) for the pinned
toolchain, sandbox setup, test commands, and a walkthrough on the local dev
server.

- [Playwright teacher replay](../../apps/web/e2e/teacher-journey.spec.ts)
  exercises finalization, byte-for-byte CSV verification, and recovery paths.
- [S01-12 replay evidence](S01-12-replay.md) records the original synthetic
  journey and its verification.
- [S02-15 onboarding rehearsal](S02-15-onboarding.md) records the clean run
  and provides the independent teammate checklist.
