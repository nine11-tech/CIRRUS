import { useEffect, useRef, useState } from "react";
import { createDemoClient } from "../../api/demo-client.js";
import type { ReviewSubmission } from "../../api/demo-contract.js";
import type { DemoApiError, FinalizedAttendance } from "../../api/types.js";
import { ExportStep } from "./ExportStep.js";
import { FinalizationStep } from "./FinalizationStep.js";
import { RecognitionStep } from "./RecognitionStep.js";
import { ReviewStep } from "./ReviewStep.js";
import { ModuleStep, RosterStep, SampleStep, SignInStep } from "./TeacherSetup.js";
import { initialDraft, ReplayRequestError, responseData } from "./replay-state.js";
import type { ReplayScreen } from "./replay-state.js";

const headings: Record<ReplayScreen["step"], string> = {
  "sign-in": "Teacher sign-in",
  modules: "Authorized module selection",
  roster: "Session and official roster",
  sample: "Synthetic sample submission",
  recognition: "Recognition processing",
  review: "Human attendance review",
  finalization: "Attendance finalization",
  export: "Authorized CSV export",
};

export function TeacherReplay() {
  const [api] = useState(createDemoClient);
  const [screen, setScreen] = useState<ReplayScreen>({ step: "sign-in" });
  const [error, setError] = useState<DemoApiError | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [completed, setCompleted] = useState<FinalizedAttendance | null>(null);
  const [downloadStarted, setDownloadStarted] = useState(false);
  const running = useRef(false);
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

  async function run(label: string, action: () => Promise<void>) {
    if (running.current) return;
    running.current = true;
    setBusy(label);
    setError(null);
    try {
      await action();
    } catch (reason) {
      const failure: DemoApiError = reason instanceof ReplayRequestError
        ? reason.apiError
        : { code: "unavailable", message: "This demo action could not be completed. Try again." };
      if (failure.code === "unauthenticated") {
        setCompleted(null);
        setScreen({ step: "sign-in" });
      }
      setError(failure);
    } finally {
      running.current = false;
      setBusy(null);
    }
  }

  function navigate(next: ReplayScreen) {
    setError(null);
    setScreen(next);
  }

  async function modules() {
    setScreen({ step: "modules", listing: null });
    setScreen({ step: "modules", listing: responseData(await api.modules()) });
  }

  async function openReview(sessionId: string) {
    const view = responseData(await api.review(sessionId));
    setScreen({ step: "review", view, draft: initialDraft(view) });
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
  const staleSession = error?.code === "stale_review" &&
    (screen.step === "review" || screen.step === "finalization")
    ? screen.view.result.sessionId
    : null;

  return (
    <section className="demo-panel" aria-labelledby="teacher-step-title">
      <h2 tabIndex={-1} ref={heading} id="teacher-step-title">{headings[screen.step]}</h2>
      {busy && <p role="status">{busy}</p>}
      {error && (
        <div className="demo-error" role="alert" tabIndex={-1} ref={errorSummary}>
          <p>{error.message}</p>
          {staleSession && <button type="button" disabled={isBusy}
            onClick={() => void run("Loading the current review…", () => openReview(staleSession))}>
            Open current review
          </button>}
        </div>
      )}
      {screen.step === "sign-in" && (
        <SignInStep loadIdentities={api.identities} busy={isBusy} onSignIn={(identityId) => {
          void run("Signing in…", async () => {
            responseData(await api.signIn(identityId));
            await modules();
          });
        }} />
      )}
      {screen.step === "modules" && (
        <ModuleStep screen={screen} busy={isBusy}
          onReload={() => void run("Loading authorized modules…", modules)}
          onModule={(moduleId) => void run("Loading attendance sessions…", async () => {
            const sessions = responseData(await api.sessions(moduleId));
            setScreen({ ...screen, selection: { moduleId, sessions } });
          })}
          onSession={(sessionId) => void run("Loading the official roster…", async () => {
            setScreen({ step: "roster", context: responseData(await api.roster(sessionId)) });
          })} />
      )}
      {screen.step === "roster" && (
        <RosterStep context={screen.context} busy={isBusy}
          canViewFinal={completed?.sessionId === screen.context.session.sessionId}
          onBack={() => void run("Loading authorized modules…", modules)}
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
          onModules={() => void run("Loading authorized modules…", modules)} />
      )}
      {screen.step !== "sign-in" && (
        <div className="demo-actions demo-session-actions">
          <button type="button" className="demo-secondary" disabled={isBusy}
            onClick={() => void run("Resetting the synthetic demo…", async () => {
              responseData(await api.reset());
              setCompleted(null);
              setDownloadStarted(false);
              setScreen({ step: "sign-in" });
            })}>Reset demo</button>
          <button type="button" className="demo-secondary" disabled={isBusy}
            onClick={() => void run("Signing out…", async () => {
              responseData(await api.signOut());
              setCompleted(null);
              setScreen({ step: "sign-in" });
            })}>Sign out</button>
        </div>
      )}
    </section>
  );
}
