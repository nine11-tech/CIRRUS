# Combined web suite with the pinned npm, #218

Local run on December 31, 2026, on a clean tree at `e593a897eecfda5e239ece6b4b58de79d7b50b14`. The commit that adds this file changes no code.

| Tool | Version |
| --- | --- |
| Node.js | 24.21.0, archive checked with the nodejs.org SHA-256 list |
| npm | 12.2.0, archive checked with the SHA-256 in [the web README](../../../apps/web/README.md) |
| Chromium | 156.0.8078.79, the Debian package, with its sandbox enabled |
| Platform | Linux x86_64 |

Commands, from `apps/web` with `CIRRUS_CHROMIUM_PATH=/usr/bin/chromium`:

| Command | Exit | Result |
| --- | --- | --- |
| `npm ci` | 0 | Installed from `package-lock.json` |
| `npm run typecheck` | 0 | Both TypeScript configurations pass |
| `npm run test:unit` | 0 | 193 passed, 9 files |
| `node --test scripts/run-acceptance.test.mjs` | 0 | 56 passed, 0 failed, 0 skipped |
| `npm run test:e2e` | 0 | Build, then 56 passed |

The unit count was 189 at `3deb333`. The four new tests cover the authorized-use notice and the session count in demo and REST mode.

## Limits

- This is a local run, not a hosted one. No hosted job runs these tests until #155 merges.
- The browser tests use simulated answers and synthetic data. The runner tests check the tool. Neither proves a DevStack deployment.
- The Chromium that Playwright pins was not used.
- The REST walkthrough and the live deployment mode were not run.
