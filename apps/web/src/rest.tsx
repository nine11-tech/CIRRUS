// REST build entry (VITE_API_MODE=rest): no MSW, real /api/v1 services behind one origin.
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { createRestClient, defaultRestConfig } from "./api/rest-client.js";
import type { TeacherBackend } from "./api/teacher-api.js";

const root = document.getElementById("root");
if (!root) throw new Error("The CIRRUS root element is missing.");

const env = import.meta.env;
const config = {
  apiBase: env.VITE_API_BASE || defaultRestConfig.apiBase,
  keystoneBase: env.VITE_KEYSTONE_BASE || defaultRestConfig.keystoneBase,
  userDomain: env.VITE_KEYSTONE_USER_DOMAIN || defaultRestConfig.userDomain,
};
for (const base of [config.apiBase, config.keystoneBase]) {
  // Same-origin paths only: the bearer token must never be sent to another origin.
  if (!/^\/[A-Za-z0-9/_-]*[A-Za-z0-9_-]$/.test(base)) throw new Error("API bases must be same-origin paths.");
}
const createBackend = (): TeacherBackend => ({
  mode: "rest", client: createRestClient(config), projectId: env.VITE_KEYSTONE_PROJECT_ID ?? "",
});

createRoot(root).render(
  <StrictMode>
    <App startup="ready" onRetry={() => undefined} mode="rest" createBackend={createBackend} />
  </StrictMode>,
);
