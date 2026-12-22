// Shared report entries keep the route template only: no IDs, names or query parameters.
const services = new Set(["auth", "students", "attendance", "recognition", "notifications"]);
const words = new Set([
  "access-checks", "current", "enrollments", "export", "finalization", "finalizations", "jobs", "me", "modules",
  "photos", "reconciliation", "reconciliations", "requests", "results", "review", "review-draft", "reviews",
  "rosters", "sessions",
]);

export function evidenceRoute(path: string): string {
  const pathname = path.split("?")[0];
  if (pathname === "/identity/v3/auth/tokens") return pathname;
  const [, api, version, service, ...rest] = pathname.split("/");
  if (api !== "api" || version !== "v1" || !services.has(service) || rest.length === 0) return "other";
  return ["/api/v1", service, ...rest.map((segment) => words.has(segment) ? segment : "{id}")].join("/");
}
