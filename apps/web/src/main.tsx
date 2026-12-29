import "./styles/app.css";

if (import.meta.env.VITE_API_MODE === "rest") {
  // Never enter a teacher credential on an origin still controlled by the demo.
  if (!window.isSecureContext || navigator.serviceWorker?.controller) {
    document.getElementById("root")!.textContent =
      "Open the teacher app on a secure origin without a service worker.";
  } else {
    void import("./rest.js");
  }
} else {
  void import("./demo.js");
}
