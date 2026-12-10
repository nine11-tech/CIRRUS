import { useEffect, useRef, useState } from "react";
import { createDemoClient } from "../../api/demo-client.js";
import type { ReviewSubmission } from "../../api/demo-contract.js";
import type { PhotoJob } from "../../api/photo-contract.js";
import type { ScopedIdentity } from "../../api/teacher-setup-contract.js";
import type { DemoApiError, FinalizedAttendance } from "../../api/types.js";
import { Feedback } from "../../components/Feedback.js";
import { Icon } from "../../components/Icon.js";
import { SignInLayout, Workspace } from "../../components/Workspace.js";
import type { WorkspaceStage } from "../../components/Workspace.js";
import { ExportStep } from "./ExportStep.js";
import { FinalizationStep } from "./FinalizationStep.js";
import { PhotoStep } from "./PhotoStep.js";
import { RecognitionStep } from "./RecognitionStep.js";
import { ReviewStep } from "./ReviewStep.js";
import { CurrentRosterStep, ModuleStep, RosterStep, SampleStep, SignInStep } from "./TeacherSetup.js";
import { initialDraft, ReplayRequestError, responseData } from "./replay-state.js";
import type { ModuleScreen, PhotoScreen, ReplayScreen } from "./replay-state.js";

const headings: Record<ReplayScreen["step"], string> = {
  "sign-in": "Teacher sign-in",
  modules: "Authorized module selection",
  "current-roster": "Current official roster",
  roster: "Session and official roster",
  sample: "Synthetic sample submission",
  photo: "Classroom photo upload",
  recognition: "Recognition processing",
  review: "Human attendance review",
  finalization: "Attendance finalization",
  export: "Authorized CSV export",
};

const loadingCurrentRoster = "Loading the current official roster…";

const setupMessages: Partial<Record<DemoApiError["code"], string>> = {
  unauthenticated: "Your synthetic sign-in is no longer valid. Sign in again to continue.",
  forbidden: "This teacher does not have access to the requested resource.",
  invalid_input: "The selected identity or resource could not be used.",
  not_found: "The requested resource is unavailable.",
  invalid_response: "The synthetic API returned an invalid response.",
  unavailable: "The synthetic demo API is unavailable. Try again.",
};

export function TeacherReplay() {
  const [api] = useState(createDemoClient);
  const [screen, setScreen] = useState<ReplayScreen>({ step: "sign-in" });
  const [identity, setIdentity] = useState<ScopedIdentity | null>(null);
  const [error, setError] = useState<DemoApiError | null>(null);
  const [retry, setRetry] = useState<(() => void) | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [completed, setCompleted] = useState<FinalizedAttendance | null>(null);
  const [downloadStarted, setDownloadStarted] = useState(false);
  const running = useRef<{ label: string; controller: AbortController } | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const errorSummary = useRef<HTMLDivElement>(null);
  const previousStep = useRef<ReplayScreen["step"]>("sign-in");

  useEffect(() => {
    if (previousStep.current !== screen.step) {
      previousStep.current = screen.step;
      heading.current?.focus();
    }
  }, [screen.step]);

  useEffect(() => {
    if (error) errorSummary.current?.focus();
  }, [error]);

  useEffect(() => () => running.current?.controller.abort(), []);

  function showSignIn() {
    setIdentity(null);
    setCompleted(null);
    setDownloadStarted(false);
    setScreen({ step: "sign-in" });
  }

  async function run<T>(
    label: string, action: (signal: AbortSignal) => Promise<T>, setup = false, retryAction?: () => void,
    canRetry?: (code: DemoApiError["code"]) => boolean,
  ): Promise<T | undefined> {
    if (running.current) return;
    const request = new AbortController();
    running.current = { label, controller: request };
    setBusy(label);
    setError(null);
    setRetry(null);
    try {
      const result = await action(request.signal);
      if (!request.signal.aborted) return result;
    } catch (reason) {
      if (request.signal.aborted) return;
      const failure: DemoApiError = reason instanceof ReplayRequestError
        ? reason.apiError
        : { code: "unavailable", message: "This demo action could not be completed. Try again." };
      if (failure.code === "unauthenticated") {
        api.clearSession();
        showSignIn();
      } else if (setup && failure.code === "forbidden") {
        setCompleted(null);
        setDownloadStarted(false);
        setScreen((current) => {
          const modules = current.step === "current-roster" ? current.previous : current;
          return modules.step === "modules" ? { step: "modules", listing: modules.listing } : current;
        });
      }
      const setupMessage = failure.code === "not_found" && label === loadingCurrentRoster
        ? "No current official roster is available for this module."
        : setupMessages[failure.code] ?? "The selected identity or resource could not be used.";
      setError({ ...failure, message: setup || failure.code === "unauthenticated" ? setupMessage : failure.message });
      if (retryAction && (failure.code === "unavailable" || canRetry?.(failure.code))) {
        setRetry(() => retryAction);
      }
    } finally {
      if (running.current?.controller === request) {
        running.current = null;
        setBusy(null);
      }
    }
  }

  function cancelRosterRead() {
    if (running.current && running.current.label !== loadingCurrentRoster) return false;
    running.current?.controller.abort();
    running.current = null;
    setBusy(null);
    return true;
  }

  function navigate(next: ReplayScreen) {
    setError(null);
    setRetry(null);
    setScreen(next);
  }

  function loadModules(scopedIdentity: ScopedIdentity) {
    void run("Loading authorized modules…", async (signal) => {
      setScreen({ step: "modules", listing: null });
      const listing = responseData(await api.authorizedModules(scopedIdentity.moduleIds, signal));
      setScreen({ step: "modules", listing });
    }, true, () => loadModules(scopedIdentity));
  }

  function reloadModules() {
    if (identity) loadModules(identity);
  }

  async function verifyIdentity() {
    const verifiedIdentity = await run("Verifying teacher identity…", async (signal) => {
      const current = responseData(await api.me(signal));
      if (!current.roles.includes("teacher")) {
        throw new ReplayRequestError({ code: "forbidden", message: "This identity is not a teacher." });
      }
      setIdentity(current);
      return current;
    }, true, () => void verifyIdentity());
    if (verifiedIdentity) loadModules(verifiedIdentity);
  }

  async function signIn(identityId: string) {
    const signedIn = await run("Signing in…", async () => {
      await api.signOut();
      return responseData(await api.signIn(identityId));
    }, true, () => void signIn(identityId));
    if (signedIn) await verifyIdentity();
  }

  function openCurrentRoster(moduleId: string, listing: ModuleScreen["listing"]) {
    const previous: ModuleScreen = { step: "modules", listing, selectedModuleId: moduleId };
    void run(loadingCurrentRoster, async (signal) => {
      setScreen({ step: "current-roster", previous, roster: null });
      const result = await api.currentOfficialRoster(moduleId, signal);
      if (signal.aborted) return;
      setScreen({ step: "current-roster", previous, roster: responseData(result) });
    }, true, () => openCurrentRoster(moduleId, listing));
  }

  function openSessions(moduleId: string, listing: ModuleScreen["listing"]) {
    const modules: ModuleScreen = { step: "modules", listing, selectedModuleId: moduleId };
    void run("Loading attendance sessions…", async () => {
      setScreen(modules);
      const sessions = responseData(await api.sessions(moduleId));
      if (sessions.some((session) => session.moduleId !== moduleId)) {
        throw new ReplayRequestError({ code: "invalid_response", message: "Unexpected attendance module." });
      }
      setScreen({ ...modules, selection: { moduleId, sessions } });
    }, true, () => openSessions(moduleId, listing));
  }

  function openSessionRoster(sessionId: string, moduleId: string, listing: ModuleScreen["listing"]) {
    void run("Loading the official roster…", async () => {
      setScreen({ step: "modules", listing, selectedModuleId: moduleId });
      const context = responseData(await api.roster(sessionId));
      if (context.session.moduleId !== moduleId) {
        throw new ReplayRequestError({ code: "invalid_response", message: "Unexpected roster module." });
      }
      setScreen({ step: "roster", context });
    }, true, () => openSessionRoster(sessionId, moduleId, listing));
  }

  async function openReview(sessionId: string, expectedJob?: PhotoJob) {
    const view = responseData(await api.review(sessionId));
    const { result } = view;
    if (expectedJob && (result.sessionId !== sessionId || result.snapshotId !== expectedJob.snapshot_id ||
        result.rosterVersion !== expectedJob.roster_version || result.id !== expectedJob.result_id ||
        result.outcome !== "completed")) {
      throw new ReplayRequestError({ code: "stale_review", message: "The completed photo result is no longer current." });
    }
    setScreen({ step: "review", view, draft: initialDraft(view) });
  }

  function processPhoto(current: PhotoScreen, file: File) {
    const session = current.context.session;
    const attempt = current.attempt ?? { key: crypto.randomUUID(), correlation: crypto.randomUUID() };
    let progress: PhotoScreen = { ...current, file, attempt };
    void run(progress.photo ? "Checking recognition status…" : "Uploading the photo…", async (signal) => {
      setScreen(progress);
      const photo = progress.photo ?? responseData(
        await api.uploadPhoto(session.sessionId, file, attempt.key, attempt.correlation, signal),
      );
      signal.throwIfAborted();
      progress = { ...progress, photo };
      setScreen(progress);

      for (let read = 0; read < 8; read++) {
        const previous = progress.job;
        const reply = previous
          ? await api.readPhotoJob(photo, session, previous.job_id, signal)
          : await api.discoverPhotoJob(photo, session, signal);
        signal.throwIfAborted();
        if (previous && !reply.ok && reply.error.code === "not_found") {
          // Retry discovery using the acknowledged photo after a missing job lookup.
          progress = { ...progress, job: undefined };
          setScreen(progress);
        }
        const job = responseData(reply);
        if (job) {
          progress = { ...progress, job };
          setScreen(progress);
          if (job.result_id !== null) return;
        }
        if (read < 7) {
          await new Promise((resolve) => window.setTimeout(resolve, Math.min(250 * 2 ** read, 1000)));
          signal.throwIfAborted();
        }
      }
      throw new ReplayRequestError({
        code: "unavailable", message: "Recognition is still pending. Retry to check the stored photo.",
      });
    }, false, () => processPhoto(progress, file), (code) =>
      code === "invalid_response" || (progress.photo !== undefined && (code === "not_found" || code === "invalid_input")),
    );
  }

  function openPhotoReview(job: PhotoJob) {
    void run("Loading human review…", () => openReview(job.session_id, job),
      false, () => openPhotoReview(job));
  }

  function saveReview(input: ReviewSubmission, current: Extract<ReplayScreen, { step: "review" }>) {
    void run("Saving the review…", async () => {
      const saved = responseData(await api.saveReview(input.sessionId, input));
      setScreen({
        step: "finalization",
        view: { ...current.view, revision: saved.revision, savedReview: saved },
        draft: current.draft,
        saved,
      });
    });
  }

  function download(attendance: FinalizedAttendance) {
    void run("Preparing CSV…", async () => {
      setDownloadStarted(false);
      const file = responseData(await api.exportCsv(attendance.sessionId));
      const bytes = Uint8Array.from(file.bytes);
      const url = URL.createObjectURL(new Blob([bytes.buffer], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      try {
        link.click();
        setDownloadStarted(true);
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    });
  }

  const isBusy = busy !== null;
  const canLeaveCurrentRoster = !isBusy || busy === loadingCurrentRoster;
  const staleSession = error?.code === "stale_review" &&
    (screen.step === "review" || screen.step === "finalization")
    ? screen.view.result.sessionId
    : null;

  const stage: WorkspaceStage = screen.step === "sign-in" ? "modules"
    : screen.step === "current-roster" ? "roster"
    : screen.step === "sample" ? "photo"
    : screen.step === "photo" && screen.photo ? "recognition"
    : screen.step === "modules" && screen.selection ? "sessions"
    : screen.step;
  const title = screen.step === "photo" && screen.photo ? headings.recognition : headings[screen.step];
  const signedIn = screen.step !== "sign-in";
  const panelStyle = screen.step === "modules" ? "dashboard-panel" : signedIn ? "workspace-panel" : "signin-panel";

  const panel = (
    <section className={`demo-panel ${panelStyle}`} aria-labelledby="teacher-step-title">
      <div className="step-heading">
        <p className="section-label">{screen.step === "modules" ? "Attendance dashboard" :
          screen.step === "sign-in" ? "Account access" : "Attendance workflow"}</p>
        <h2 tabIndex={-1} ref={heading} id="teacher-step-title">{title}</h2>
      </div>
      {busy && <Feedback tone="loading">{busy}</Feedback>}
      {error && (
        <div className="demo-error" role="alert" tabIndex={-1} ref={errorSummary}>
          <p className="error-message"><Icon name="alert" />{error.message}</p>
          {retry && <button type="button" onClick={() => {
            heading.current?.focus();
            retry();
          }}>Retry</button>}
          {staleSession && <button type="button" disabled={isBusy}
            onClick={() => void run("Loading the current review…", () => openReview(staleSession))}>
            Open current review
          </button>}
        </div>
      )}
      {screen.step === "sign-in" && (
        <SignInStep loadIdentities={api.identities} busy={isBusy} onSignIn={(identityId) => void signIn(identityId)} />
      )}
      {screen.step === "modules" && (
        <ModuleStep screen={screen} busy={isBusy}
          onSelectModule={(moduleId) => navigate({ step: "modules", listing: screen.listing, selectedModuleId: moduleId })}
          onModule={(moduleId) => openSessions(moduleId, screen.listing)}
          onCurrentRoster={(moduleId) => openCurrentRoster(moduleId, screen.listing)}
          onSession={(sessionId, moduleId) => openSessionRoster(sessionId, moduleId, screen.listing)} />
      )}
      {screen.step === "current-roster" && (
        <CurrentRosterStep roster={screen.roster} canGoBack={canLeaveCurrentRoster} onBack={() => {
          if (cancelRosterRead()) navigate(screen.previous);
        }} />
      )}
      {screen.step === "roster" && (
        <RosterStep context={screen.context} busy={isBusy}
          canViewFinal={completed?.sessionId === screen.context.session.sessionId}
          onBack={reloadModules}
          onPhoto={() => navigate({ step: "photo", context: screen.context, file: null })}
          onContinue={() => {
            if (screen.context.session.state !== "finalized") {
              navigate({ step: "sample", context: screen.context });
            } else if (completed?.sessionId === screen.context.session.sessionId) {
              setDownloadStarted(false);
              navigate({ step: "export", attendance: completed });
            }
          }} />
      )}
      {screen.step === "sample" && (
        <SampleStep initialCase={screen.caseName} busy={isBusy}
          onBack={() => navigate({ step: "roster", context: screen.context })}
          onSubmit={(caseName) => void run("Submitting the synthetic sample…", async () => {
            const job = responseData(await api.submitJob(screen.context.session.sessionId, { caseName }));
            setScreen({ step: "recognition", context: screen.context, caseName, job });
          })} />
      )}
      {screen.step === "photo" && (
        <PhotoStep screen={screen} busy={isBusy} canReselect={!screen.photo && error?.code === "invalid_input"}
          onSelect={(file) => navigate({ ...screen, file })}
          onUpload={(file) => processPhoto(screen, file)}
          onReview={openPhotoReview}
          onBack={() => navigate({ step: "roster", context: screen.context })}
          onReselect={() => navigate({ step: "photo", context: screen.context, file: null })} />
      )}
      {screen.step === "recognition" && (
        <RecognitionStep job={screen.job} busy={isBusy}
          onAdvance={() => void run("Advancing recognition…", async () => {
            const job = responseData(await api.advanceJob(screen.context.session.sessionId, screen.job.id));
            setScreen({ ...screen, job });
          })}
          onReview={() => void run("Loading human review…", () => openReview(screen.context.session.sessionId))}
          onRetry={() => navigate({ step: "sample", context: screen.context, caseName: screen.caseName })} />
      )}
      {screen.step === "review" && (
        <ReviewStep key={screen.view.result.id} view={screen.view} draft={screen.draft}
          busy={isBusy} onDraft={(draft) => setScreen({ ...screen, draft })}
          onSave={(input) => saveReview(input, screen)} />
      )}
      {screen.step === "finalization" && (
        <FinalizationStep saved={screen.saved} busy={isBusy}
          onBack={() => navigate({ step: "review", view: screen.view, draft: screen.draft })}
          onConfirm={(reason) => void run("Finalizing reviewed attendance…", async () => {
            const { review, revision } = screen.saved;
            const { sessionId, snapshotId, rosterVersion, recognitionResultId } = review;
            const attendance = responseData(await api.finalize(sessionId, {
              sessionId, snapshotId, rosterVersion, recognitionResultId, revision, reason,
            }));
            setCompleted(attendance);
            setDownloadStarted(false);
            setScreen({ step: "export", attendance });
          })} />
      )}
      {screen.step === "export" && (
        <ExportStep attendance={screen.attendance} busy={isBusy} downloadStarted={downloadStarted}
          onDownload={() => download(screen.attendance)}
          onModules={reloadModules} />
      )}
      {screen.step !== "sign-in" && (
        <div className="demo-actions demo-session-actions">
          <button type="button" className="demo-secondary" disabled={isBusy}
            onClick={() => void run("Resetting the synthetic demo…", async () => {
              responseData(await api.reset());
              showSignIn();
            })}><Icon name="reset" />Reset demo</button>
          <button type="button" className="demo-secondary" disabled={screen.step === "current-roster" ? !canLeaveCurrentRoster : isBusy}
            onClick={() => {
              if (screen.step === "current-roster" && !cancelRosterRead()) return;
              void run("Signing out…", async () => {
                showSignIn();
                const result = await api.signOut();
                if (!result.ok && result.error.code !== "unauthenticated") responseData(result);
              }, true);
            }}><Icon name="exit" />Sign out</button>
        </div>
      )}
    </section>
  );

  return signedIn ? (
    <Workspace stage={stage} subject={identity?.subjectId} project={identity?.projectId}>{panel}</Workspace>
  ) : (
    <SignInLayout>{panel}</SignInLayout>
  );
}
