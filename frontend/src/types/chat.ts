/**
 * Chat types, mirroring `backend/app/schemas/chat.py` (TASK-402/403).
 *
 * The SSE stream carries unnamed events (only `data:` lines). The payload shape tells the
 * kinds apart: `{token}` | `{done: true, usage, citations}` | `{error}`.
 */

/** Request body of `POST /api/v1/chat` (`ChatRequest`; the backend rejects extra fields). */
export interface ChatRequest {
  /** The question; 1..4000 characters, not blank. */
  query: string;
  /** Project to search; 1..36 characters. */
  project_id: string;
}

/** A retrieved chunk the answer cites (`Citation`). */
export interface Citation {
  document_id: string;
  document_filename: string;
  http_method: string | null;
  route_path: string | null;
  chunk_id: string;
}

/** Provider-reported token usage (`TokenUsagePayload`). */
export interface TokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

/** Payload of the final event of a completed answer (`ChatDone`). */
export interface ChatDone {
  done: true;
  usage: TokenUsage | null;
  citations: Citation[];
}

/** Parsed, validated SSE events from `POST /api/v1/chat`. */
export type ChatStreamEvent =
  | { type: "token"; token: string }
  | { type: "done"; done: ChatDone }
  | { type: "error"; message: string };

// --- TASK-605: assistant UI types ------------------------------------------------------------

/** One turn of the on-screen conversation. Held in component state only (no backend history). */
export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  /** Assistant lifecycle; user messages are always `done`. */
  status: "streaming" | "done" | "error" | "stopped";
  /** Deduplicated citations from the `done` event (assistant only). */
  citations: Citation[];
  /** User-safe failure text, set when `status === "error"`. */
  error?: string;
  /** Project the answer was generated for; needed to resolve a citation's chunk. */
  projectId?: string;
}

/**
 * Exact stored chunk a citation points at. NOT part of the current backend: proposed
 * `GET /api/v1/projects/{project_id}/chunks/{chunk_id}` (see TASK-605 report).
 */
export interface ChunkSource {
  chunk_id: string;
  document_id: string;
  document_filename: string;
  http_method: string | null;
  route_path: string | null;
  content: string;
}
