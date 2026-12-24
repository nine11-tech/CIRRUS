// REST build entry (VITE_API_MODE=rest): no MSW, real /api/v1 services behind one origin.
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { createRestClient } from "./api/rest-client.js";
import { restConfig } from "./api/rest-config.js";
import type { TeacherBackend } from "./api/teacher-api.js";

const root = document.getElementById("root");
if (!root) throw new Error("The CIRRUS root element is missing.");

const env = import.meta.env;
// Throws before rendering if a base would send the password or bearer to another origin.
const config = restConfig({
  VITE_API_BASE: env.VITE_API_BASE, VITE_KEYSTONE_BASE: env.VITE_KEYSTONE_BASE,
  VITE_KEYSTONE_USER_DOMAIN: env.VITE_KEYSTONE_USER_DOMAIN,
}, window.location.href);
const createBackend = (): TeacherBackend => ({
  mode: "rest", client: createRestClient(config), projectId: env.VITE_KEYSTONE_PROJECT_ID ?? "",
});

createRoot(root).render(
  <StrictMode>
    <App startup="ready" onRetry={() => undefined} mode="rest" createBackend={createBackend} />
  </StrictMode>,
);
