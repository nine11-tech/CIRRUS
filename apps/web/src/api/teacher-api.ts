import type { createCanonicalCore } from "./canonical-client.js";
import type { createDemoClient } from "./demo-client.js";
import type {
  CsvDownload, FinalizeRequest, ReviewSubmission, ReviewView, SavedReview, SessionRoster,
} from "./demo-contract.js";
import type { RestClient } from "./rest-client.js";
import type { AttendanceSession, DemoApiResponse, FinalizedAttendance } from "./types.js";

type Canonical = ReturnType<typeof createCanonicalCore>["methods"];

/** The operations the teacher screens use in both API modes. */
export interface TeacherApi extends Canonical {
  clearSession(): void;
  signOut(): Promise<DemoApiResponse<null>>;
  sessions(moduleId: string): Promise<DemoApiResponse<readonly AttendanceSession[]>>;
  roster(sessionId: string): Promise<DemoApiResponse<SessionRoster>>;
  review(sessionId: string, resultId?: string): Promise<DemoApiResponse<ReviewView>>;
  saveReview(sessionId: string, input: ReviewSubmission): Promise<DemoApiResponse<SavedReview>>;
  finalize(sessionId: string, input: FinalizeRequest): Promise<DemoApiResponse<FinalizedAttendance>>;
  exportCsv(sessionId: string): Promise<DemoApiResponse<CsvDownload>>;
}

export type DemoClient = ReturnType<typeof createDemoClient>;

export type TeacherBackend =
  | { readonly mode: "demo"; readonly client: DemoClient }
  | { readonly mode: "rest"; readonly client: RestClient; readonly projectId: string };
