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

function render(workerUnavailable: boolean) {
  app.render(
    <StrictMode>
      <App workerUnavailable={workerUnavailable} />
    </StrictMode>,
  );
}

void startDemoWorker().then(
  () => render(false),
  () => render(true),
);
