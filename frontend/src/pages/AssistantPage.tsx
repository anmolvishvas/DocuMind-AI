import { ArrowUp, Sparkles, Square } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent } from "react";

import { isApiError } from "../api/client";
import { listProjects } from "../api/projects";
import { streamChat } from "../api/sse";
import { CitationDrawer } from "../components/chat/CitationDrawer";
import { MessageBubble } from "../components/chat/MessageBubble";
import { uniqueCitations } from "../components/chat/citations";
import { Button } from "../components/ui/button";
import { PageHeader } from "../components/layout/PageHeader";
import { ProjectSelect } from "../components/layout/ProjectSelect";
import type { ChatMessage, Citation } from "../types/chat";
import type { Project } from "../types/project";

const MAX_QUERY_LENGTH = 4000; // ChatRequest.query max_length in the backend
const NEAR_BOTTOM_PX = 96;

/** Starter questions shown in the empty state; clicking one fills the input (never auto-sends). */
const SUGGESTIONS = [
  "What endpoints are available?",
  "How does authentication work?",
  "Show an example request body for creating a resource.",
] as const;

interface Selection {
  messageId: string;
  chunkId: string;
}

/**
 * One conversation for one project. The backend `POST /api/v1/chat` takes only
 * `{query, project_id}` (no history), so every question is answered independently; the
 * transcript below is local display state only.
 */
function Conversation({ projectId }: { projectId: string }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [selection, setSelection] = useState<Selection | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const counter = useRef(0);
  const endRef = useRef<HTMLDivElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const stick = useRef(true); // follow the stream only while the reader is at the bottom

  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => {
    if (stick.current) endRef.current?.scrollIntoView?.({ block: "end" });
  }, [messages]);
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 192)}px`;
  }, [input]);

  const onScroll = () => {
    const el = logRef.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
  };

  const patch = useCallback((id: string, change: (m: ChatMessage) => ChatMessage) => {
    setMessages((all) => all.map((m) => (m.id === id ? change(m) : m)));
  }, []);

  const send = useCallback(async () => {
    const query = input.trim();
    if (query === "" || query.length > MAX_QUERY_LENGTH || abortRef.current) return;
    const n = ++counter.current;
    const assistantId = `a${n}`;
    setMessages((all) => [
      ...all,
      { id: `u${n}`, role: "user", content: query, status: "done", citations: [] },
      { id: assistantId, role: "assistant", content: "", status: "streaming", citations: [], projectId },
    ]);
    setInput("");
    stick.current = true; // a new question always jumps to the latest turn
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;
    const result = await streamChat(
      { query, project_id: projectId },
      {
        onToken: (token) => patch(assistantId, (m) => ({ ...m, content: m.content + token })),
        onDone: (done) => patch(assistantId, (m) => ({ ...m, status: "done", citations: uniqueCitations(done.citations) })),
        onError: (error) =>
          patch(assistantId, (m) => ({
            ...m,
            status: "error",
            error: isApiError(error) || error.kind !== "interrupted" ? error.message : `${error.message} The answer above may be incomplete.`,
          })),
      },
      { signal: controller.signal },
    );
    if (result.status === "aborted") patch(assistantId, (m) => (m.status === "streaming" ? { ...m, status: "stopped" } : m));
    if (abortRef.current === controller) {
      abortRef.current = null;
      setBusy(false);
    }
  }, [input, patch, projectId]);

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  const onSelectCitation = (message: ChatMessage, citation: Citation): void =>
    setSelection({ messageId: message.id, chunkId: citation.chunk_id });

  const selectedMessage = selection ? messages.find((m) => m.id === selection.messageId) : undefined;
  const canSend = input.trim() !== "" && input.length <= MAX_QUERY_LENGTH && !busy;

  return (
    <div className="flex min-h-0 flex-1 gap-4">
      <section aria-label="Conversation" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-surface/40">
        <div ref={logRef} onScroll={onScroll} className="min-h-0 flex-1 overflow-y-auto" role="log" aria-live="polite" aria-label="Messages">
          <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-6 sm:px-6">
            {messages.length === 0 && (
              <div className="flex flex-col items-center px-2 py-10 text-center">
                <span aria-hidden="true" className="flex h-12 w-12 items-center justify-center rounded-xl bg-brand/15 text-indigo-300 ring-1 ring-inset ring-brand/30">
                  <Sparkles className="h-6 w-6" />
                </span>
                <h2 className="mt-4 text-lg font-semibold text-foreground">Ask about your API</h2>
                <p className="mt-1.5 max-w-md text-sm text-muted">Ask a question about this project's API documentation. Answers cite the exact passages they came from.</p>
                <div className="mt-6 flex w-full max-w-md flex-col gap-2">
                  {SUGGESTIONS.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => {
                        setInput(q);
                        textareaRef.current?.focus();
                      }}
                      className="rounded-lg border border-border bg-surface px-3 py-2 text-left text-sm text-zinc-300 transition-colors hover:border-brand/50 hover:bg-brand/10 hover:text-foreground"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((m) => (
              <MessageBubble
                key={m.id}
                message={m}
                selectedChunkId={selection?.messageId === m.id ? selection.chunkId : null}
                onSelectCitation={onSelectCitation}
              />
            ))}
            <div ref={endRef} />
          </div>
        </div>
        <form
          className="border-t border-border bg-background/60 p-3 sm:px-6"
          onSubmit={(event) => {
            event.preventDefault();
            void send();
          }}
        >
          <div className="mx-auto flex w-full max-w-3xl items-end gap-2 rounded-xl border border-border bg-surface p-2 shadow-surface transition-colors focus-within:border-brand/60 focus-within:ring-1 focus-within:ring-brand/40">
            <textarea
              ref={textareaRef}
              aria-label="Ask a question"
              rows={1}
              value={input}
              maxLength={MAX_QUERY_LENGTH}
              placeholder="Ask about an endpoint, parameter or schema…"
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={onKeyDown}
              className="max-h-48 min-h-[2.25rem] flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-foreground placeholder:text-muted focus-visible:outline-none focus-visible:ring-0 focus-visible:ring-offset-0"
            />
            {busy ? (
              <Button variant="outline" aria-label="Stop generating" onClick={() => abortRef.current?.abort()}>
                <Square className="h-3.5 w-3.5" /> Stop
              </Button>
            ) : (
              <Button type="submit" aria-label="Send" disabled={!canSend}>
                <ArrowUp className="h-4 w-4" /> Send
              </Button>
            )}
          </div>
          <p className="mx-auto mt-1.5 hidden max-w-3xl px-1 text-[11px] text-muted sm:block">
            Enter to send · Shift+Enter for a new line
            {input.length > MAX_QUERY_LENGTH * 0.8 && <span className="float-right">{input.length}/{MAX_QUERY_LENGTH}</span>}
          </p>
        </form>
      </section>
      {selection && selectedMessage?.projectId && (
        <CitationDrawer
          projectId={selectedMessage.projectId}
          citations={selectedMessage.citations}
          selectedChunkId={selection.chunkId}
          onSelect={(c) => onSelectCitation(selectedMessage, c)}
          onClose={() => setSelection(null)}
        />
      )}
    </div>
  );
}

export default function AssistantPage() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    listProjects(controller.signal).then(
      (list) => {
        if (!controller.signal.aborted) setProjects(list);
      },
      (e: unknown) => {
        if (!controller.signal.aborted) setError(isApiError(e) ? `Could not load projects: ${e.message}` : "Could not load projects.");
      },
    );
    return () => controller.abort();
  }, [attempt]);

  const projectId = projects ? (projects.find((p) => p.id === chosen)?.id ?? projects[0]?.id ?? null) : null;

  return (
    <main className="mx-auto flex h-[calc(100dvh-3.5rem)] w-full max-w-[1600px] flex-col gap-4 px-4 py-5 sm:px-8 sm:py-6">
      <PageHeader title="AI Documentation Assistant" description="Answers are grounded in your uploaded documents; click a source to see the exact passage.">
        {projects && projects.length > 0 && <ProjectSelect id="assistant-project" projects={projects} value={projectId ?? ""} onChange={setChosen} />}
      </PageHeader>
      {projects === null && error === null && <div role="status" className="text-sm text-muted">Loading projects…</div>}
      {error !== null && (
        <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
          {error}
          <button type="button" onClick={() => setAttempt((n) => n + 1)} className="ml-3 underline">Retry</button>
        </div>
      )}
      {projects !== null && projectId === null && (
        <p className="rounded-xl border border-dashed border-zinc-700 p-10 text-center text-sm text-muted">Create a project and upload documentation to start asking questions.</p>
      )}
      {projectId !== null && <Conversation key={projectId} projectId={projectId} />}
    </main>
  );
}
