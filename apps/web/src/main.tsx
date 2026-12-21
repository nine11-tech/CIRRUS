import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { startDemoWorker } from "./mocks/browser.js";
import "./styles/app.css";

const root = document.getElementById("root");

if (!root) {
  throw new Error("The CIRRUS root element is missing.");
}

const app = createRoot(root);

function render(startup: "loading" | "ready" | "failed") {
  app.render(
    <StrictMode>
      <App startup={startup} onRetry={start} />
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
