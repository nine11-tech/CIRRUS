import type { ReactNode } from "react";
import { Icon } from "./Icon.js";

export function Feedback({ tone, children }: {
  tone: "loading" | "empty" | "success" | "error";
  children: ReactNode;
}) {
  return (
    <p className={`feedback feedback-${tone}`} role={tone === "error" ? "alert" : "status"}>
      {tone === "loading" ? <span className="spinner" aria-hidden="true" /> :
        <Icon name={tone === "success" ? "check" : tone === "empty" ? "roster" : "alert"} />}
      <span>{children}</span>
    </p>
  );
}
