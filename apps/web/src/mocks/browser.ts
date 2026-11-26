import { setupWorker } from "msw/browser";
import { HttpNetworkFrame } from "msw/experimental";
import { createAttendanceState } from "./attendance-state.js";
import { createDemoHandlers, isDemoPath } from "./handlers.js";

export async function startDemoWorker(): Promise<void> {
  if (!window.isSecureContext || !("serviceWorker" in navigator)) {
    throw new Error("The synthetic demo requires service worker support.");
  }
  const worker = setupWorker(
    ...createDemoHandlers(createAttendanceState(), window.location.origin),
  );
  const registration = await worker.start({
    serviceWorker: { url: "/mockServiceWorker.js", options: { scope: "/" } },
    quiet: true,
    onUnhandledFrame({ frame }) {
      if (frame instanceof HttpNetworkFrame && isDemoPath(new URL(frame.data.request.url).pathname)) {
        // MSW 3 logging defaults do not reject an unhandled frame.
        throw new Error("No synthetic handler matches this demo request.");
      }
    },
  });
  if (!registration) {
    await worker.stop();
    throw new Error("The synthetic demo worker did not register.");
  }
}
