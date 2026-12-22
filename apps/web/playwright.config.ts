import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:4173";
const chromiumPath = process.env.CIRRUS_CHROMIUM_PATH;

export default defineConfig({
  testDir: ".",
  testMatch: "**/e2e/**/*.spec.ts",
  // REST walkthrough and deployment acceptance need a live stack; see their own configs.
  testIgnore: ["**/e2e/rest/**", "**/e2e/deployment/**"],
  tsconfig: "./tsconfig.node.json",
  workers: 1,
  use: {
    baseURL,
    browserName: "chromium",
    // The acceptance runner decides whether to keep artifacts after checking the CSV.
    ...(process.env.CIRRUS_ACCEPTANCE_FLIP_PA !== undefined && {
      trace: "on",
      screenshot: "on",
    }),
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
