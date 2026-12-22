import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const appRoot = fileURLToPath(new URL(".", import.meta.url));
const fixtureDirectory = new URL("../../tests/fixtures/attendance/", import.meta.url);
const allowedFixtures = [
  fileURLToPath(new URL("official-roster.json", fixtureDirectory)),
  fileURLToPath(new URL("recognition-cases.json", fixtureDirectory)),
];

const apiMode = process.env.VITE_API_MODE ?? "demo";
if (apiMode !== "demo" && apiMode !== "rest") {
  throw new Error("VITE_API_MODE must be demo or rest");
}

export default defineConfig({
  define: { "import.meta.env.VITE_API_MODE": JSON.stringify(apiMode) },
  root: appRoot,
  plugins: [react()],
  publicDir: apiMode === "rest" ? false : "public",
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    fs: {
      strict: true,
      allow: [appRoot, ...allowedFixtures],
      deny: [
        ".env",
        ".env.*",
        "*.{crt,pem,key,p12,pfx,cer,der}",
        ".npmrc",
        ".yarnrc.yml",
        "**/.git/**",
        "**/tests/fixtures/attendance/{review-decisions.json,expected-reviewed.csv}",
      ],
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
    strictPort: true,
  },
});
