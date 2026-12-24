import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:4173";
const chromiumPath = process.env.CIRRUS_CHROMIUM_PATH;

export default defineConfig({
  testDir: ".",
  testMatch: "**/e2e/**/*.spec.ts",
  // REST walkthrough needs a live stack; see playwright.rest.config.ts.
  testIgnore: "**/e2e/rest/**",
  tsconfig: "./tsconfig.node.json",
  workers: 1,
  use: {
    baseURL,
    browserName: "chromium",
    launchOptions: {
      chromiumSandbox: true,
      ...(chromiumPath ? { executablePath: chromiumPath } : {}),
    },
  },
  webServer: {
    command: "npm run preview",
    url: baseURL,
    reuseExistingServer: false,
  },
});
