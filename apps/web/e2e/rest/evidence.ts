// Never include dynamic path segments or query parameters in the shared report.
export function evidenceRoute(path: string): string {
  if (path.startsWith("/identity/")) return "identity";
  return /^\/api\/v1\/(auth|students|attendance|recognition|notifications)(?:\/|$)/.exec(path)?.[1] ?? "other";
}
