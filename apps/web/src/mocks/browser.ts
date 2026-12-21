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
  try {
    const registration = await worker.start({
      serviceWorker: { url: "/mockServiceWorker.js", options: { scope: "/" } },
      quiet: true,
      onUnhandledFrame({ frame }) {
        if (frame instanceof HttpNetworkFrame && isDemoPath(new URL(frame.data.request.url).pathname)) {
          throw new Error("No synthetic handler matches this demo request.");
        }
      },
    });
    if (!registration) throw new Error("The synthetic demo worker did not register.");
  } catch (error) {
    await worker.stop();
    throw error;
  }
}
