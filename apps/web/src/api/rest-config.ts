// Build-time REST settings. The Keystone password and bearer go to these bases, so each one is
// resolved as the browser would resolve it and must stay on the page's own origin.
import type { RestConfig } from "./rest-client.js";

export type RestEnv = Readonly<Partial<Record<
  "VITE_API_BASE" | "VITE_KEYSTONE_BASE" | "VITE_KEYSTONE_USER_DOMAIN", string>>>;

export const defaultRestConfig: RestConfig = {
  apiBase: "/api/v1", keystoneBase: "/identity/v3", userDomain: "Default",
};

/**
 * Resolve a base against the page and return it as an absolute URL without a trailing slash.
 * Requests use this returned value, so the URL that was checked is the URL that is called.
 */
export function sameOriginBase(base: string, pageUrl: string): string {
  const page = new URL(pageUrl);
  let url: URL;
  try {
    url = new URL(base, page);
  } catch {
    throw new Error("API bases must be valid same-origin URLs.");
  }
  if (!["http:", "https:"].includes(url.protocol) || url.origin !== page.origin) {
    throw new Error("API bases must stay on the page's origin.");
  }
  // Paths are appended to the base, so nothing may follow its own path.
  if (url.username || url.password || /[?#]/.test(base)) {
    throw new Error("API bases must not contain credentials, a query or a fragment.");
  }
  return url.origin + url.pathname.replace(/\/+$/, "");
}

export function restConfig(env: RestEnv, pageUrl: string): RestConfig {
  return {
    apiBase: sameOriginBase(env.VITE_API_BASE || defaultRestConfig.apiBase, pageUrl),
    keystoneBase: sameOriginBase(env.VITE_KEYSTONE_BASE || defaultRestConfig.keystoneBase, pageUrl),
    userDomain: env.VITE_KEYSTONE_USER_DOMAIN || defaultRestConfig.userDomain,
  };
}
