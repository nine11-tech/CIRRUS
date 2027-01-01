import { useEffect, useRef, useState } from "react";
import type { DemoApiResponse, SimulatedIdentity, Student } from "../../api/types.js";
import type { SessionRoster } from "../../api/demo-contract.js";
import type { StoredRecognitionCaseName } from "../../mocks/fixtures.js";
import type { CurrentOfficialRoster } from "../../api/teacher-setup-contract.js";
import type { KeystonePassword } from "../../api/rest-client.js";
import type { ModuleScreen } from "./replay-state.js";

import { Feedback } from "../../components/Feedback.js";
import { Icon } from "../../components/Icon.js";

type IdentitiesRequest = () => Promise<DemoApiResponse<readonly SimulatedIdentity[]>>;

export function SignInStep({ loadIdentities, busy, onSignIn }: {
  loadIdentities: IdentitiesRequest;
  busy: boolean;
  onSignIn: (identityId: string) => void;
}) {
  const [load, setLoad] = useState(0);
  const [result, setResult] = useState<Awaited<ReturnType<IdentitiesRequest>> | null>(null);
  const [identityId, setIdentityId] = useState("");
  const error = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (result?.ok === false) error.current?.focus();
  }, [result]);

  useEffect(() => {
    let active = true;
    void loadIdentities().then((response) => {
      if (active) setResult(response);
    });
    return () => { active = false; };
  }, [loadIdentities, load]);

  const teachers = result?.ok ? result.data.filter(({ demoRole }) => demoRole === "teacher") : [];
  return (
    <>
      <p>Choose a synthetic teacher identity to begin. No real student or biometric data is used.</p>
      {result === null && <Feedback tone="loading">Loading synthetic identities…</Feedback>}
      {result?.ok === false && (
        <div>
          <p className="feedback feedback-error" role="alert" tabIndex={-1} ref={error}>Synthetic teacher identities could not be loaded.</p>
          <button type="button" onClick={() => { setResult(null); setLoad((count) => count + 1); }}>
            Retry loading identities
          </button>
        </div>
      )}
      {result?.ok === true && teachers.length === 0 && <Feedback tone="empty">No synthetic teacher identities are available.</Feedback>}
      {teachers.length > 0 && (
        <form className="demo-form" onSubmit={(event) => {
          event.preventDefault();
          if (identityId) onSignIn(identityId);
        }}>
          <label htmlFor="teacher-identity">Teacher identity</label>
          <select id="teacher-identity" value={identityId} disabled={busy}
            onChange={(event) => setIdentityId(event.target.value)} required>
            <option value="">Choose an identity</option>
            {teachers.map(({ id, displayName }) => <option key={id} value={id}>{displayName}</option>)}
          </select>
          <div className="demo-actions"><button disabled={busy || !identityId}>Sign in<Icon name="arrow" /></button></div>
        </form>
      )}
    </>
  );
}

/** REST mode: Keystone v3 password authentication, scoped to one project. */
export function KeystoneSignInStep({ defaultProjectId, busy, onSignIn }: {
  defaultProjectId: string;
  busy: boolean;
  onSignIn: (credentials: KeystonePassword) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [projectId, setProjectId] = useState(defaultProjectId);
  return (
    <>
      <p>Sign in with your Keystone account. CIRRUS stores no password; the token stays in this tab’s memory.</p>
      <form className="demo-form" autoComplete="on" onSubmit={(event) => {
        event.preventDefault();
        if (!username || !password || !projectId) return;
        const credentials = { username, password, projectId };
        setPassword("");
        onSignIn(credentials);
      }}>
        <label htmlFor="keystone-username">Username</label>
        <input id="keystone-username" name="username" autoComplete="username" required disabled={busy}
          value={username} onChange={(event) => setUsername(event.target.value)} />
        <label htmlFor="keystone-password">Password</label>
        <input id="keystone-password" name="password" type="password" autoComplete="current-password" required
          disabled={busy} value={password} onChange={(event) => setPassword(event.target.value)} />
        <label htmlFor="keystone-project">Project ID</label>
        <input id="keystone-project" name="project" required disabled={busy} spellCheck={false}
          value={projectId} onChange={(event) => setProjectId(event.target.value.trim())} />
        <div className="demo-actions"><button disabled={busy || !username || !password || !projectId}>Sign in<Icon name="arrow" /></button></div>
      </form>
    </>
  );
}

export function ModuleStep({ screen, busy, onSelectModule, onModule, onCurrentRoster, onSession, onCreateSession }: {
  screen: ModuleScreen;
  busy: boolean;
  onCurrentRoster: (moduleId: string) => void;
  /** REST mode only: create a session bound to the current official roster. */
  onCreateSession?: (moduleId: string) => void;
  onSelectModule: (id: string) => void;
  onModule: (id: string) => void;
  onSession: (id: string, moduleId: string) => void;
}) {
  const moduleId = screen.selectedModuleId ?? "";
  const sessions = screen.selection?.moduleId === moduleId ? screen.selection.sessions : undefined;
  const [sessionId, setSessionId] = useState("");
  const [typedSessionId, setTypedSessionId] = useState("");
  const modules = screen.listing;
  if (!modules) return null;
  if (modules.length === 0) {
    return <Feedback tone="empty">No modules are assigned to this synthetic identity.</Feedback>;
  }

  return (
    <>
      <div className="dashboard-cards">
        <div className="dashboard-card dashboard-card-primary">
          <div className="dashboard-card-title">
            <h3>Authorized {modules.length === 1 ? "module" : "modules"}</h3>
            <span className="icon-tile"><Icon name="grid" /></span>
          </div>
          <strong>{modules.length}</strong>
        </div>
        <div className="dashboard-card dashboard-card-secondary">
          <div className="dashboard-card-title">
            <h3>Attendance sessions</h3>
            <span className="icon-tile"><Icon name="calendar" /></span>
          </div>
          {onCreateSession ? (
            // Attendance v1 has no session listing, so a count here would look like a total.
            <p>Start a session here, or open one by its ID.</p>
          ) : sessions === undefined ? (
            <p>Select a module to load its sessions.</p>
          ) : (
            <div className="dashboard-card-value"><strong>{sessions.length}</strong><span>in selected module</span></div>
          )}
        </div>
        <div className="dashboard-card dashboard-card-contrast">
          <div className="dashboard-card-title">
            <h3>Human review</h3>
            <span className="icon-tile"><Icon name="review" /></span>
          </div>
          <p>Verify attendance decisions before finalizing.</p>
        </div>
      </div>
      <div className="dashboard-forms">
        <form className="demo-form form-card" onSubmit={(event) => {
          event.preventDefault();
          if (moduleId) {
            setSessionId("");
            onModule(moduleId);
          }
        }}>
          <h3>Module access</h3>
          <label htmlFor="demo-module">Module</label>
          <select id="demo-module" value={moduleId} disabled={busy} required onChange={(event) => {
            onSelectModule(event.target.value);
            setSessionId("");
          }}>
            <option value="">Choose a permitted module</option>
            {modules.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
          </select>
          <div className="demo-actions">
            <button disabled={busy || !moduleId}>Load sessions<Icon name="arrow" /></button>
            <button type="button" className="demo-secondary" disabled={busy || !moduleId}
              onClick={() => onCurrentRoster(moduleId)}>View current official roster</button>
            {onCreateSession && <button type="button" disabled={busy || !moduleId}
              onClick={() => onCreateSession(moduleId)}>Start a new attendance session</button>}
          </div>
        </form>
        {onCreateSession && moduleId && (
          // Attendance v1 has no session listing; an existing session is opened by its ID.
          <form className="demo-form form-card" onSubmit={(event) => {
            event.preventDefault();
            const id = typedSessionId.trim();
            if (id) onSession(id, moduleId);
          }}>
            <h3>Existing session</h3>
            <label htmlFor="session-id">Existing session ID</label>
            <input id="session-id" value={typedSessionId} disabled={busy} spellCheck={false}
              onChange={(event) => setTypedSessionId(event.target.value)} />
            <div className="demo-actions"><button disabled={busy || !typedSessionId.trim()}>Open session</button></div>
          </form>
        )}
        {sessions?.length === 0 && <Feedback tone="empty">No attendance sessions are available for this module.</Feedback>}
        {sessions && sessions.length > 0 && (
          <form className="demo-form form-card" onSubmit={(event) => {
            event.preventDefault();
            if (sessionId) {
              setSessionId("");
              onSession(sessionId, moduleId);
            }
          }}>
            <h3>Session management</h3>
            <label htmlFor="demo-session">Attendance session</label>
            <select id="demo-session" value={sessionId} disabled={busy} required
              onChange={(event) => setSessionId(event.target.value)}>
              <option value="">Choose an attendance session</option>
              {sessions.map((session) => (
                <option value={session.sessionId} key={session.sessionId}>{session.sessionId}</option>
              ))}
            </select>
            <div className="demo-actions"><button disabled={busy || !sessionId}>Open official roster</button></div>
          </form>
        )}
      </div>
    </>
  );
}

function RosterTable({ students }: { students: readonly Student[] }) {
  return (
    <div className="table-frame">
      <table className="demo-table">
        <caption>Official roster in snapshot order</caption>
        <thead><tr><th scope="col">Student ID</th><th scope="col">Official name</th></tr></thead>
        <tbody>
          {students.map(({ id, name }) => (
            <tr key={id}><th scope="row">{id}</th><td>{name}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function CurrentRosterStep({ roster, canGoBack, onBack }: {
  roster: CurrentOfficialRoster | null;
  canGoBack: boolean;
  onBack: () => void;
}) {
  return (
    <>
      {roster && (
        <>
          <p className="metadata">Module {roster.moduleId} · Snapshot {roster.id} v{roster.version} · {roster.students.length} students</p>
          <p className="metadata">Source {roster.sourceId} · Captured <time dateTime={roster.capturedAt}>{roster.capturedAt}</time></p>
          <RosterTable students={roster.students} />
        </>
      )}
      <div className="demo-actions">
        <button type="button" className="demo-secondary" disabled={!canGoBack} onClick={onBack}>Back to modules</button>
      </div>
    </>
  );
}

export function RosterStep({ context, canViewFinal, busy, samples = true, onContinue, onBack, onPhoto }: {
  context: SessionRoster;
  /** Demo only: stored synthetic samples instead of a photo. */
  samples?: boolean;
  canViewFinal: boolean;
  busy: boolean;
  onContinue: () => void;
  onBack: () => void;
  onPhoto: () => void;
}) {
  const { session, roster } = context;
  const finalized = session.state === "finalized";
  return (
    <>
      <p className="metadata">{session.sessionId} · {roster.id} v{roster.version} · {roster.students.length} students</p>
      <RosterTable students={roster.students} />
      {finalized && !canViewFinal && <p>{samples
        ? "Attendance is already finalized. Reset the demo to start a new replay."
        : "Attendance is already finalized for this session."}</p>}
      <div className="demo-actions">
        {!finalized && <button type="button" disabled={busy} onClick={onPhoto}><Icon name="image" />Choose a classroom photo</button>}
        {(finalized || samples) && <button type="button" className={finalized ? undefined : "demo-secondary"}
          disabled={busy || (finalized && !canViewFinal)} onClick={onContinue}>
          {finalized ? "View finalized attendance" : "Continue to sample"}
        </button>}
        <button type="button" className="demo-secondary" disabled={busy} onClick={onBack}>Back to modules</button>
      </div>
    </>
  );
}

const sampleChoices: ReadonlyArray<readonly [StoredRecognitionCaseName, string]> = [
  ["reviewed-example", "Mixed detections"], ["failed", "Failed recognition"],
  ["incomplete", "Incomplete recognition"], ["no-faces", "Completed with zero faces"],
  ["low-confidence", "Low-confidence detection"], ["outside-roster", "Outside-roster detection"],
];

export function SampleStep({ initialCase, busy, onSubmit, onBack }: {
  initialCase?: StoredRecognitionCaseName;
  busy: boolean;
  onSubmit: (caseName: StoredRecognitionCaseName) => void;
  onBack: () => void;
}) {
  const [selection, setSelection] = useState<string>(initialCase ?? "");
  const selected = sampleChoices.find(([caseName]) => caseName === selection);
  return (
    <>
      <p>Choose a stored synthetic sample. This demonstration uses sample identifiers.</p>
      <form className="demo-form" onSubmit={(event) => {
        event.preventDefault();
        if (selected) onSubmit(selected[0]);
      }}>
        <label htmlFor="synthetic-sample">Synthetic sample</label>
        <select id="synthetic-sample" value={selection} required disabled={busy}
          onChange={(event) => setSelection(event.target.value)}>
          <option value="">Choose a synthetic sample</option>
          {sampleChoices.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
        <div className="demo-actions">
          <button disabled={busy || !selected}>Submit synthetic sample</button>
          <button type="button" className="demo-secondary" disabled={busy} onClick={onBack}>Back to roster</button>
        </div>
      </form>
      <details className="demo-alternative">
        <summary>Non-biometric attendance information</summary>
        <p>Use your institution’s approved non-biometric attendance process. Contact your attendance coordinator for the applicable procedure.</p>
      </details>
    </>
  );
}
