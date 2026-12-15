/**
 * Upload and ingestion stage tracker. Every stage shown is one the client really observed:
 * the request in flight (indeterminate: `fetch` exposes no upload progress), then the document
 * status reported by `GET /api/v1/documents/{id}` (PENDING/PARSING -> INDEXING -> READY, or
 * FAILED). No percentages are invented.
 */
export type UploadStatus = "selected" | "uploading" | "processing" | "success" | "error";

/** Last non-terminal document status seen (tells where ingestion was when it failed). */
export type ObservedStage = "PENDING" | "PARSING" | "INDEXING" | null;

type StepState = "pending" | "active" | "done" | "failed";

const STEPS = ["File selected", "Uploaded", "Parsing", "Indexing", "Ready"] as const;
type Steps = readonly [StepState, StepState, StepState, StepState, StepState];

/** Index of the step that is in progress for a document stage. */
function stageIndex(stage: ObservedStage): number {
  return stage === "INDEXING" ? 3 : 2; // PENDING is queued for parsing
}

function statesFor(status: UploadStatus, stage: ObservedStage): Steps {
  switch (status) {
    case "selected":
      return ["done", "pending", "pending", "pending", "pending"];
    case "uploading":
      return ["done", "active", "pending", "pending", "pending"];
    case "processing": {
      const at = stageIndex(stage);
      return STEPS.map((_, i): StepState => (i < at ? "done" : i === at ? "active" : "pending")) as unknown as Steps;
    }
    case "success":
      return ["done", "done", "done", "done", "done"];
    case "error": {
      if (stage === null) return ["done", "failed", "pending", "pending", "pending"]; // upload itself failed
      const at = stageIndex(stage);
      return STEPS.map((_, i): StepState => (i < at ? "done" : i === at ? "failed" : "pending")) as unknown as Steps;
    }
  }
}

const DOT: Record<StepState, string> = {
  pending: "border-zinc-600 text-transparent",
  active: "border-brand bg-brand/20 text-brand motion-safe:animate-pulse",
  done: "border-emerald-500 bg-emerald-500 text-zinc-950",
  failed: "border-rose-500 bg-rose-500 text-zinc-950",
};

const GLYPH: Record<StepState, string> = { pending: "", active: "•", done: "✓", failed: "✕" };

interface UploadProgressProps {
  status: UploadStatus;
  /** Last non-terminal document status observed; `null` when none (e.g. the upload request failed). */
  stage?: ObservedStage;
}

export function UploadProgress({ status, stage = null }: UploadProgressProps) {
  const states = statesFor(status, stage);
  const indeterminate = status === "uploading" || status === "processing";
  const barLabel =
    status === "uploading"
      ? "Uploading and validating"
      : status === "processing"
        ? "Processing document"
        : status === "success"
          ? "Document ready"
          : "Upload progress";

  return (
    <div className="space-y-3">
      {/* No aria-valuenow while indeterminate: the real percentage is unknown. */}
      <div
        role="progressbar"
        aria-label={barLabel}
        {...(indeterminate ? {} : { "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": status === "success" ? 100 : 0 })}
        className="h-1.5 overflow-hidden rounded-full bg-zinc-800"
      >
        <div
          className={[
            "h-full rounded-full transition-all duration-500 motion-reduce:transition-none",
            indeterminate ? "w-1/3 animate-indeterminate bg-brand" : "",
            status === "success" ? "w-full bg-emerald-500" : "",
            status === "error" ? "w-full bg-rose-500" : "",
            status === "selected" ? "w-0" : "",
          ].join(" ")}
        />
      </div>
      <ol className="flex flex-wrap gap-x-5 gap-y-2">
        {STEPS.map((label, index) => {
          const state = states[index] ?? "pending";
          return (
            <li
              key={label}
              data-state={state}
              aria-current={state === "active" ? "step" : undefined}
              className="flex items-center gap-2 text-xs"
            >
              <span
                aria-hidden="true"
                className={`flex h-4 w-4 items-center justify-center rounded-full border text-[10px] font-bold transition-colors duration-300 ${DOT[state]}`}
              >
                {GLYPH[state]}
              </span>
              <span className={state === "pending" ? "text-muted" : "text-foreground"}>
                {label}
                <span className="sr-only"> ({state})</span>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
