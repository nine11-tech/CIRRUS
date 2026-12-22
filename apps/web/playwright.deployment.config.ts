import { readFileSync } from "node:fs";
import { defineConfig } from "@playwright/test";

// S04-07 deployment mode. Started only by scripts/run-acceptance.mjs --mode deployment, which first
// verifies the server's TLS chain and host name with the supplied CA and passes the verified key here.
const baseURL = process.env.CIRRUS_DEPLOY_BASE_URL;
const spki = process.env.CIRRUS_DEPLOY_SPKI;
if (!baseURL?.startsWith("https://") || !spki || !process.env.CIRRUS_DEPLOY_PLAN) {
  throw new Error("Start deployment acceptance with npm run test:acceptance -- --mode deployment");
}
const chromiumPath = process.env.CIRRUS_CHROMIUM_PATH;
// The address the runner connected to and verified; Chromium must not resolve the host name again.
const resolved = process.env.CIRRUS_DEPLOY_RESOLVE;
const host = new URL(baseURL).hostname;

export default defineConfig({
  testDir: "./e2e/deployment",
  tsconfig: "./tsconfig.node.json",
  workers: 1,
  retries: 0,
  // Larger than the sum of the stage budgets in the spec.
  timeout: JSON.parse(readFileSync(new URL("./e2e/deployment/stage-budgets.json", import.meta.url), "utf8")).testTimeoutMs,
  use: {
    baseURL,
    browserName: "chromium",
    acceptDownloads: true,
    // Traces, screenshots and videos would capture typed credentials and roster pages.
    trace: "off",
    screenshot: "off",
    video: "off",
    ignoreHTTPSErrors: false,
    launchOptions: {
      chromiumSandbox: true,
      // Accept only the key the runner verified against the CA, and connect directly.
      args: [`--ignore-certificate-errors-spki-list=${spki}`, "--no-proxy-server",
        ...(resolved ? [`--host-resolver-rules=MAP ${host} ${resolved.includes(":") ? `[${resolved}]` : resolved}`] : [])],
      ...(chromiumPath ? { executablePath: chromiumPath } : {}),
    },
  },
});
