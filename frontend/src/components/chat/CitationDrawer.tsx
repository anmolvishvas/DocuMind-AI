import { FileText, X } from "lucide-react";
import { useEffect, useState } from "react";

import { getChunk } from "../../api/chunks";
import { isApiError } from "../../api/client";
import { cn } from "../../lib/utils";
import type { ChunkSource, Citation } from "../../types/chat";
import { Button } from "../ui/button";
import { Skeleton } from "../ui/skeleton";
import { MethodBadge } from "../explorer/MethodBadge";

export interface CitationDrawerProps {
  projectId: string;
  /** Every source cited by the answer that was clicked. */
  citations: readonly Citation[];
  /** `chunk_id` of the selected citation. */
  selectedChunkId: string;
  onSelect: (citation: Citation) => void;
  onClose: () => void;
  /** Injectable for tests. */
  loadChunk?: typeof getChunk;
}

type Load = { state: "loading" } | { state: "ready"; chunk: ChunkSource } | { state: "error"; message: string };

function failureText(error: unknown): string {
  if (isApiError(error) && error.status === 404) {
    return "The source text for this citation could not be found. The backend has no chunk lookup for this id.";
  }
  return isApiError(error) ? `Could not load the source text: ${error.message}` : "Could not load the source text.";
}

function Meta({ citation }: { citation: Citation }) {
  return (
    <div className="space-y-2 rounded-lg border border-border bg-background/50 p-3">
      <p className="flex items-center gap-2 text-sm font-medium text-foreground">
        <FileText aria-hidden="true" className="h-4 w-4 shrink-0 text-indigo-300" />
        <span className="break-all">{citation.document_filename || "Unknown document"}</span>
      </p>
      {citation.route_path ? (
        <div className="flex min-w-0 items-center gap-2">
          {citation.http_method && <MethodBadge method={citation.http_method} />}
          <span className="break-all font-mono text-[13px] text-foreground">{citation.route_path}</span>
        </div>
      ) : (
        <p className="text-xs text-muted">No route associated with this source.</p>
      )}
    </div>
  );
}

/** Side panel (bottom sheet on small screens) showing the exact chunk a citation points at. */
export function CitationDrawer({ projectId, citations, selectedChunkId, onSelect, onClose, loadChunk = getChunk }: CitationDrawerProps) {
  const selected = citations.find((c) => c.chunk_id === selectedChunkId) ?? null;
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoad({ state: "loading" });
    loadChunk(projectId, selectedChunkId, controller.signal).then(
      (chunk) => {
        if (!controller.signal.aborted) setLoad({ state: "ready", chunk });
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setLoad({ state: "error", message: failureText(error) });
      },
    );
    return () => controller.abort();
  }, [projectId, selectedChunkId, attempt, loadChunk]);

  const others = citations.filter((c) => c.chunk_id !== selectedChunkId);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <>
      {/* Below xl the drawer overlays the chat instead of squeezing it; click outside to dismiss. */}
      <div aria-hidden="true" onClick={onClose} className="fixed inset-0 z-30 bg-black/50 xl:hidden" />
      <aside
        aria-label="Source context"
        className="fixed inset-x-0 bottom-0 z-40 flex max-h-[80vh] flex-col rounded-t-xl border border-border bg-surface shadow-popover md:inset-y-0 md:left-auto md:right-0 md:max-h-none md:w-[26rem] md:rounded-none md:rounded-l-xl xl:static xl:z-auto xl:w-[24rem] xl:shrink-0 xl:rounded-xl xl:shadow-surface"
      >
      <header className="flex items-center justify-between gap-2 border-b border-border px-4 py-3">
        <h2 className="text-sm font-semibold text-foreground">Source</h2>
        <Button variant="ghost" size="icon" aria-label="Close source panel" onClick={onClose}>
          <X className="h-4 w-4" />
        </Button>
      </header>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
        {selected ? <Meta citation={selected} /> : <p className="text-sm text-muted">This source is no longer available.</p>}

        <section aria-label="Cited source chunk" aria-live="polite">
          {load.state === "loading" && (
            <div role="status" aria-label="Loading source" className="space-y-2">
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-5/6" />
              <Skeleton className="h-4 w-2/3" />
            </div>
          )}
          {load.state === "error" && (
            <div role="alert" className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
              <p>{load.message}</p>
              <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>Retry</Button>
            </div>
          )}
          {load.state === "ready" && (
            <div className="overflow-hidden rounded-lg border border-brand/40 border-l-4 border-l-brand bg-brand/10" data-testid="source-chunk" data-chunk-id={load.chunk.chunk_id}>
              <pre className="whitespace-pre-wrap break-words p-3 font-mono text-[13px] leading-relaxed text-foreground">{load.chunk.content}</pre>
            </div>
          )}
        </section>

        {others.length > 0 && (
          <section aria-label="Other sources in this answer" className="space-y-1.5">
            <h3 className="text-[11px] font-medium uppercase tracking-wide text-muted">Other sources</h3>
            <ul className="space-y-1">
              {others.map((c) => (
                <li key={c.chunk_id}>
                  <button
                    type="button"
                    onClick={() => onSelect(c)}
                    className={cn("w-full rounded-md border border-border px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-zinc-800/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-glow")}
                  >
                    <span className="block truncate text-foreground">{c.document_filename}</span>
                    {c.route_path && <span className="block truncate font-mono text-muted">{c.http_method ? `${c.http_method} ` : ""}{c.route_path}</span>}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
      </aside>
    </>
  );
}
