import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { createDemoClient } from "./api/demo-client.js";
import type { TeacherBackend } from "./api/teacher-api.js";
import { startDemoWorker } from "./mocks/browser.js";

const root = document.getElementById("root");

if (!root) {
  throw new Error("The CIRRUS root element is missing.");
}

const app = createRoot(root);
const createBackend = (): TeacherBackend => ({ mode: "demo", client: createDemoClient() });

function render(startup: "loading" | "ready" | "failed") {
  app.render(
    <StrictMode>
      <App startup={startup} onRetry={start} createBackend={createBackend} />
    </StrictMode>,
  );
}

function start() {
  render("loading");
  void startDemoWorker().then(
    () => render("ready"),
    () => render("failed"),
  );
}

start();
