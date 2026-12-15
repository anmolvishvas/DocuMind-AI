import { useCallback, useEffect, useRef, useState } from "react";
import type { ChangeEvent, DragEvent, KeyboardEvent } from "react";

import { CheckCircle2, FileText, UploadCloud } from "lucide-react";

import { isApiError } from "../../api/client";
import type { DocumentResponse } from "../../api/client";
import { ALLOWED_EXTENSIONS, MAX_UPLOAD_BYTES, formatBytes, validateFile } from "./fileValidation";
import { cn } from "../../lib/utils";
import { Button } from "../ui/button";
import { UploadProgress } from "./UploadProgress";
import type { ObservedStage, UploadStatus } from "./UploadProgress";

export interface DropzoneProps {
  /** Performs the upload. Reject with an error to show a failure; honour `signal` to support cancel. */
  onUpload: (file: File, signal: AbortSignal) => Promise<DocumentResponse>;
  /**
   * Reads the document's current ingestion status. When given, the zone keeps polling after the
   * upload until the document is `READY` or `FAILED`; without it, success only means "uploaded".
   */
  fetchStatus?: (documentId: string, signal: AbortSignal) => Promise<DocumentResponse>;
  /** Delay between status polls. */
  pollIntervalMs?: number;
  /** Disables selection and upload (e.g. no project selected). */
  disabled?: boolean;
  /** Shown while disabled to explain why. */
  disabledReason?: string;
  maxSizeBytes?: number;
}

type Phase = "idle" | UploadStatus;

function errorMessage(error: unknown): string {
  if (isApiError(error)) return error.message;
  return error instanceof Error ? error.message : "Upload failed.";
}

/** Resolves after `ms`, or rejects with an `AbortError` when `signal` aborts. */
function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(new DOMException("Aborted", "AbortError"));
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

export function Dropzone({
  onUpload,
  fetchStatus,
  pollIntervalMs = 1500,
  disabled = false,
  disabledReason,
  maxSizeBytes = MAX_UPLOAD_BYTES,
}: DropzoneProps) {
  const [file, setFile] = useState<File | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [validationError, setValidationError] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [result, setResult] = useState<DocumentResponse | null>(null);
  const [stage, setStage] = useState<ObservedStage>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);

  const inputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const busyRef = useRef(false); // synchronous guard against double submits
  const dragDepth = useRef(0); // dragenter/leave fire for children too
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      abortRef.current?.abort(); // never leave a request running for an unmounted zone
    };
  }, []);

  const locked = disabled || phase === "uploading" || phase === "processing";

  const select = useCallback(
    (files: FileList | File[] | null) => {
      if (locked || !files || files.length === 0) return;
      setNotice(null);
      if (files.length > 1) {
        setValidationError("Upload one file at a time.");
        return;
      }
      const candidate = files[0];
      if (!candidate) return;
      const problem = validateFile(candidate, maxSizeBytes);
      if (problem) {
        setValidationError(problem);
        return;
      }
      setValidationError(null);
      setUploadError(null);
      setResult(null);
      setStage(null);
      setFile(candidate);
      setPhase("selected");
    },
    [locked, maxSizeBytes],
  );

  const openPicker = () => {
    if (!locked) inputRef.current?.click();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openPicker();
    }
  };

  const onInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    select(event.target.files);
    event.target.value = ""; // allow re-selecting the same file after removing it
  };

  const onDragEnter = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    if (locked) return;
    dragDepth.current += 1;
    setDragging(true);
  };
  const onDragOver = (event: DragEvent<HTMLDivElement>) => event.preventDefault(); // required to allow drop
  const onDragLeave = () => {
    dragDepth.current = Math.max(0, dragDepth.current - 1);
    if (dragDepth.current === 0) setDragging(false);
  };
  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    select(event.dataTransfer.files);
  };

  const remove = () => {
    if (phase === "uploading" || phase === "processing") return;
    setFile(null);
    setPhase("idle");
    setUploadError(null);
    setResult(null);
    setNotice(null);
  };

  const upload = async () => {
    if (!file || busyRef.current || disabled) return;
    busyRef.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    setPhase("uploading");
    setUploadError(null);
    setNotice(null);
    setStage(null);
    try {
      let current = await onUpload(file, controller.signal);
      if (!mounted.current) return;
      setResult(current);
      while (current.status !== "READY" && current.status !== "FAILED" && fetchStatus) {
        setStage(current.status);
        setPhase("processing");
        await wait(pollIntervalMs, controller.signal);
        current = await fetchStatus(current.id, controller.signal);
        if (!mounted.current) return;
        setResult(current);
      }
      if (current.status === "FAILED") {
        setUploadError(current.error_message ?? "Processing failed.");
        setPhase("error");
      } else {
        setPhase("success");
      }
    } catch (error) {
      if (!mounted.current) return;
      if (controller.signal.aborted || (isApiError(error) && error.kind === "aborted")) {
        setPhase("selected");
        setNotice("Upload cancelled. The server may still finish processing a file it already received.");
      } else {
        setUploadError(errorMessage(error));
        setPhase("error");
      }
    } finally {
      busyRef.current = false;
      if (abortRef.current === controller) abortRef.current = null;
    }
  };

  const cancel = () => abortRef.current?.abort();

  const invalid = validationError !== null;
  const zoneTone = disabled
    ? "cursor-not-allowed border-zinc-800 bg-surface/50 opacity-60"
    : dragging
      ? "border-brand bg-brand/10"
      : invalid
        ? "border-rose-500/70 bg-rose-500/5"
        : "border-zinc-700 bg-surface/50 hover:border-brand/60 hover:bg-brand/5";

  return (
    <div className="space-y-4">
      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        aria-disabled={locked}
        aria-label="Upload documentation file: drag and drop or browse"
        aria-describedby="dropzone-hint"
        data-dragging={dragging}
        data-invalid={invalid}
        onClick={openPicker}
        onKeyDown={onKeyDown}
        onDragEnter={onDragEnter}
        onDragOver={onDragOver}
        onDragLeave={onDragLeave}
        onDrop={onDrop}
        className={`flex flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-6 py-10 text-center transition-colors duration-200 focus-visible:ring-offset-0 ${locked ? "" : "cursor-pointer"} ${zoneTone}`}
      >
        <span aria-hidden="true" className={cn("flex h-11 w-11 items-center justify-center rounded-xl bg-zinc-800 text-indigo-300 transition-colors", dragging && "bg-brand/25")}>
          <UploadCloud className="h-5 w-5" />
        </span>
        <p className="text-sm font-medium text-foreground">
          {dragging ? "Drop to select file" : "Drag & drop documentation, or click to browse"}
        </p>
        <p id="dropzone-hint" className="text-xs text-muted">
          {disabled && disabledReason
            ? disabledReason
            : `${ALLOWED_EXTENSIONS.join(", ")} · up to ${formatBytes(maxSizeBytes)}`}
        </p>
        <input
          ref={inputRef}
          data-testid="dropzone-input"
          type="file"
          className="sr-only"
          tabIndex={-1}
          aria-label="Choose documentation file"
          accept={ALLOWED_EXTENSIONS.join(",")}
          disabled={disabled}
          onChange={onInputChange}
          onClick={(event) => event.stopPropagation()} // a click here must not re-open the picker
        />
      </div>

      {validationError && (
        <p role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {validationError}
        </p>
      )}

      {file && (
        <div className="space-y-4 rounded-xl border border-border bg-surface p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-3">
              <span aria-hidden="true" className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-zinc-800 text-zinc-300">
                <FileText className="h-4 w-4" />
              </span>
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-foreground" title={file.name}>
                  {file.name}
                </p>
                <p className="text-xs text-muted">{formatBytes(file.size)}</p>
              </div>
            </div>
            <div className="flex shrink-0 gap-2">
              {phase === "uploading" || phase === "processing" ? (
                <Button variant="outline" size="sm" onClick={cancel}>
                  Cancel
                </Button>
              ) : (
                <>
                  <Button variant="outline" size="sm" onClick={remove} aria-label={`Remove ${file.name}`}>
                    Remove
                  </Button>
                  {phase !== "success" && (
                    <Button size="sm" onClick={() => void upload()} disabled={disabled}>
                      {phase === "error" ? "Retry upload" : "Upload"}
                    </Button>
                  )}
                </>
              )}
            </div>
          </div>

          {phase !== "idle" && <UploadProgress status={phase} stage={stage} />}

          <div aria-live="polite" className="text-xs">
            {phase === "uploading" && <p className="text-muted">Uploading… the server validates the file as it arrives.</p>}
            {notice && <p className="text-muted">{notice}</p>}
            {phase === "processing" && result && (
              <p className="text-muted">Uploaded. The server is processing {result.filename} ({result.status.toLowerCase()})…</p>
            )}
            {phase === "success" && result && (
              <p role="status" className="flex items-start gap-1.5 text-emerald-400">
                <CheckCircle2 className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                {result.status === "READY"
                  ? `${result.filename} is processed and ready to search.`
                  : `Uploaded ${result.filename} (status ${result.status}); processing is not being tracked here.`}
              </p>
            )}
          </div>
          {phase === "error" && uploadError && (
            <p role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {result?.status === "FAILED" ? "Processing failed" : "Upload failed"}: {uploadError}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
