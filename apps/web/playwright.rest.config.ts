import { defineConfig } from "@playwright/test";

// R1 REST walkthrough against a running stack (tests/integration/r1_rest/r1_stack.py).
// Not part of `npm run test:e2e`; the stack supplies R1_BASE_URL and synthetic credentials.
const baseURL = process.env.R1_BASE_URL;
if (!baseURL) throw new Error("R1_BASE_URL is required; start it with tests/integration/r1_rest/r1_stack.py");
const chromiumPath = process.env.CIRRUS_CHROMIUM_PATH;

export default defineConfig({
  testDir: "./e2e/rest",
  tsconfig: "./tsconfig.node.json",
  workers: 1,
  retries: 0,
  timeout: 120_000,
  use: {
    baseURL,
    browserName: "chromium",
    acceptDownloads: true,
    launchOptions: { chromiumSandbox: true, ...(chromiumPath ? { executablePath: chromiumPath } : {}) },
  },
});
