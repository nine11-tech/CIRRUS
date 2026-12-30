import type { ReactNode } from "react";
import type { TeacherBackend } from "../api/teacher-api.js";
import { Icon } from "./Icon.js";
import type { IconName } from "./Icon.js";

const stages = [
  { id: "modules", label: "Dashboard", icon: "grid" },
  { id: "sessions", label: "Sessions", icon: "calendar" },
  { id: "roster", label: "Official roster", icon: "roster" },
  { id: "photo", label: "Photo upload", icon: "image" },
  { id: "recognition", label: "Recognition", icon: "scan" },
  { id: "review", label: "Human review", icon: "review" },
  { id: "finalization", label: "Finalization", icon: "lock" },
  { id: "export", label: "CSV export", icon: "download" },
] as const satisfies readonly { id: string; label: string; icon: IconName }[];

const authorizedUse = "Authorized use only. Recognition only proposes attendance; you review every student before finalizing.";

export type WorkspaceStage = typeof stages[number]["id"];

export function Workspace({ mode, stage, subject, project, children }: {
  mode: TeacherBackend["mode"];
  stage: WorkspaceStage;
  subject?: string;
  project?: string;
  children: ReactNode;
}) {
  return (
    <div className="workspace">
      <aside className="workspace-rail" aria-label="Attendance workflow">
        <div className="rail-heading">
          <span className="rail-title">Teacher workspace</span>
          <span className="rail-current" aria-hidden="true">{stages.find(({ id }) => id === stage)?.label}</span>
        </div>
        <ol className="workflow">
          {stages.map(({ id, label, icon }) => (
            <li key={id} aria-current={id === stage ? "step" : undefined}>
              <Icon name={icon} /><span>{label}</span>
            </li>
          ))}
        </ol>
        {subject && (
          <div className="workspace-account">
            <span className="icon-tile"><Icon name="user" /></span>
            <p>Teacher {subject} · Project {project}</p>
          </div>
        )}
        {mode === "rest" && <p className="metadata">{authorizedUse}</p>}
      </aside>
      <div className="workspace-main">{children}</div>
    </div>
  );
}

export function SignInLayout({ mode, children }: { mode: TeacherBackend["mode"]; children: ReactNode }) {
  return (
    <div className="signin-layout">
      <div className="signin-feature">
        <span className="icon-tile"><Icon name="cloud" /></span>
        <div>
          <p className="feature-label">Teacher workspace</p>
          <h2>Classroom attendance</h2>
          <p>{mode === "demo"
            ? "Use a synthetic roster to rehearse attendance from photo upload through human review and CSV export."
            : authorizedUse}</p>
        </div>
        <ol className="signin-journey">
          <li><Icon name="image" />Upload photo</li>
          <li><Icon name="review" />Review attendance</li>
          <li><Icon name="download" />Export CSV</li>
        </ol>
      </div>
      {children}
    </div>
  );
}
