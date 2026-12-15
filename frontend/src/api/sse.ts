/**
 * POST-based Server-Sent Events consumer (TASK-602). No React, no EventSource.
 *
 * Backend contract (`backend/app/rag/service.py`, `schemas/chat.py`):
 * - `POST /api/v1/chat` answers `text/event-stream` with *unnamed* events: one `data:` line of
 *   JSON each. The payload shape identifies the kind:
 *   `{"token": string}` | `{"done": true, "usage": {...}|null, "citations": [...]}` | `{"error": string}`.
 * - Failures before streaming starts (blank query, unknown project, embedding/search failure)
 *   are ordinary JSON error responses with a non-2xx status.
 * - The backend sends no event `id` and cannot replay: a new POST starts a brand-new
 *   generation. `Last-Event-ID` is therefore NOT used.
 *
 * Reconnection (safest behaviour this contract allows):
 * - Retry (exponential backoff, capped, limited attempts) ONLY while nothing has been delivered
 *   to the caller, i.e. no token and no done event. Re-sending then cannot duplicate or lose
 *   tokens. Retryable: network failures, 408/429/500/502/503/504, and a stream that closes
 *   before delivering anything.
 * - Once a token has been delivered, a dropped connection is reported as an `interrupted`
 *   error and NOT retried: a fresh generation would differ from the partial answer already
 *   shown, and tokens would be duplicated or mixed. The caller decides whether to ask again.
 * - Never retried: 4xx (except 408/429), a server `error` event, a protocol violation, an abort.
 */

import {
  ApiError,
  buildUrl,
  toHttpError,
  toTransportError,
  type RequestOptions,
} from "./client";
import type { ChatDone, ChatRequest, ChatStreamEvent, Citation, TokenUsage } from "../types/chat";

// --- Parser ----------------------------------------------------------------------------------

/** One dispatched SSE event, per the WHATWG field rules. */
export interface RawSseEvent {
  /** Value of `event:` (default `"message"`). */
  event: string;
  /** `data:` lines joined with `\n`. */
  data: string;
  /** Last `id:` seen on the stream, or `""`. */
  id: string;
  /** `retry:` in ms if the event set one. */
  retry?: number;
}

export interface SseParser {
  /** Feed a decoded text chunk; complete events are emitted synchronously. */
  feed(chunk: string): void;
  /** Stream closed: process a trailing unterminated line/event, then reset. */
  end(): void;
}

/**
 * Incremental SSE parser. Chunk boundaries may fall anywhere (mid-line, between `\r` and
 * `\n`); LF, CRLF and CR line endings are accepted; `:` comment lines are ignored; multiple
 * `data:` lines are joined with `\n`; a blank line dispatches. An event with no `data:` field
 * is not dispatched. `end()` also dispatches a final event that lacks its blank line.
 */
export function createSseParser(onEvent: (event: RawSseEvent) => void): SseParser {
  let pending = ""; // incomplete trailing line
  let skipLeadingLf = false; // previous chunk ended with "\r"
  let started = false;
  let eventName = "";
  let dataLines: string[] = [];
  let lastId = "";
  let retry: number | undefined;

  const dispatch = (): void => {
    if (dataLines.length > 0) {
      const event: RawSseEvent = { event: eventName || "message", data: dataLines.join("\n"), id: lastId };
      if (retry !== undefined) event.retry = retry;
      onEvent(event);
    }
    eventName = "";
    dataLines = [];
    retry = undefined;
  };

  const processLine = (line: string): void => {
    if (line === "") return dispatch();
    if (line.startsWith(":")) return; // comment / keep-alive
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    switch (field) {
      case "event":
        eventName = value;
        break;
      case "data":
        dataLines.push(value);
        break;
      case "id":
        if (!value.includes("\0")) lastId = value;
        break;
      case "retry":
        if (/^\d+$/.test(value)) retry = Number(value);
        break;
      default:
        break; // unknown fields are ignored per spec
    }
  };

  return {
    feed(chunk: string): void {
      let text = chunk;
      if (!started && text.length > 0) {
        started = true;
        if (text.startsWith("﻿")) text = text.slice(1);
      }
      if (skipLeadingLf && text.length > 0) {
        if (text.startsWith("\n")) text = text.slice(1);
        skipLeadingLf = false;
      }
      text = pending + text;
      pending = "";
      let start = 0;
      for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (ch !== "\n" && ch !== "\r") continue;
        processLine(text.slice(start, i));
        if (ch === "\r") {
          if (text[i + 1] === "\n") i++;
          else if (i + 1 === text.length) skipLeadingLf = true;
        }
        start = i + 1;
      }
      pending = text.slice(start);
    },
    end(): void {
      if (pending !== "") processLine(pending);
      pending = "";
      skipLeadingLf = false;
      dispatch();
    },
  };
}

// --- Event decoding --------------------------------------------------------------------------

/** The stream violated the backend contract (bad JSON or an unknown payload shape). */
export class SseProtocolError extends Error {
  readonly payload: string;
  readonly cause: unknown;
  constructor(message: string, payload: string, cause?: unknown) {
    super(message);
    this.cause = cause;
    this.name = "SseProtocolError";
    this.payload = payload;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function parseCitation(value: unknown): Citation | null {
  if (!isRecord(value)) return null;
  const { document_id, document_filename, http_method, route_path, chunk_id } = value;
  if (typeof document_id !== "string" || typeof document_filename !== "string") return null;
  if (typeof chunk_id !== "string") return null;
  // The backend always sends these two keys; tolerate absence as null.
  const method = http_method ?? null;
  const route = route_path ?? null;
  if (!isNullableString(method) || !isNullableString(route)) return null;
  return { document_id, document_filename, http_method: method, route_path: route, chunk_id };
}

function parseUsage(value: unknown): TokenUsage | null | undefined {
  if (value === null || value === undefined) return null;
  if (!isRecord(value)) return undefined;
  const { prompt_tokens, completion_tokens, total_tokens } = value;
  if (
    typeof prompt_tokens !== "number" ||
    typeof completion_tokens !== "number" ||
    typeof total_tokens !== "number"
  ) {
    return undefined;
  }
  return { prompt_tokens, completion_tokens, total_tokens };
}

/** Decode one event's `data` into a typed chat event; throws `SseProtocolError` if invalid. */
export function parseChatEvent(data: string): ChatStreamEvent {
  let json: unknown;
  try {
    json = JSON.parse(data);
  } catch (error) {
    throw new SseProtocolError("Received a stream event that is not valid JSON.", data, error);
  }
  if (!isRecord(json)) throw new SseProtocolError("Unexpected stream event shape.", data);

  if (typeof json.token === "string") return { type: "token", token: json.token };
  if (typeof json.error === "string") return { type: "error", message: json.error };
  if (json.done === true) {
    const usage = parseUsage(json.usage);
    const rawCitations = json.citations ?? [];
    if (usage === undefined || !Array.isArray(rawCitations)) {
      throw new SseProtocolError("Malformed completion event.", data);
    }
    const citations: Citation[] = [];
    for (const raw of rawCitations as unknown[]) {
      const citation = parseCitation(raw);
      if (citation === null) throw new SseProtocolError("Malformed citation in completion event.", data);
      citations.push(citation);
    }
    const done: ChatDone = { done: true, usage, citations };
    return { type: "done", done };
  }
  throw new SseProtocolError("Unexpected stream event shape.", data);
}

// --- Streaming -------------------------------------------------------------------------------

export type StreamErrorKind =
  | "server" // the backend sent an `error` event (message is user-safe)
  | "interrupted" // connection closed/failed after output began, or before `done`
  | "protocol" // invalid JSON / unknown event shape
  | "retries_exhausted"; // every attempt failed before any output was delivered

export class StreamError extends Error {
  readonly kind: StreamErrorKind;
  /** Tokens already delivered to `onToken` when this error occurred. */
  readonly tokensDelivered: number;
  /** Number of reconnect attempts made (0 = none). */
  readonly attempts: number;
  readonly cause: unknown;

  constructor(
    kind: StreamErrorKind,
    message: string,
    options: { tokensDelivered?: number; attempts?: number; cause?: unknown } = {},
  ) {
    super(message);
    this.name = "StreamError";
    this.cause = options.cause;
    this.kind = kind;
    this.tokensDelivered = options.tokensDelivered ?? 0;
    this.attempts = options.attempts ?? 0;
  }
}

export type ChatStreamError = ApiError | StreamError;

export interface ChatStreamHandlers {
  /** Each generated text delta, in order, exactly once. */
  onToken?: (token: string) => void;
  /** Final event: usage and citations. Called at most once. */
  onDone?: (done: ChatDone) => void;
  /** Terminal failure. Not called for a caller-initiated abort. Called at most once. */
  onError?: (error: ChatStreamError) => void;
  /** About to wait `delayMs` and reconnect (nothing has been delivered yet). */
  onRetry?: (info: { attempt: number; delayMs: number; error: ChatStreamError }) => void;
}

export interface RetryOptions {
  /** Reconnect attempts after the first try. Default 3. */
  maxRetries?: number;
  /** First delay in ms; doubles each attempt. Default 500. */
  baseDelayMs?: number;
  /** Delay cap in ms. Default 8000. */
  maxDelayMs?: number;
}

export interface ChatStreamOptions extends Pick<RequestOptions, "fetchImpl"> {
  signal?: AbortSignal;
  retry?: RetryOptions;
  /** Injectable for deterministic tests. Must reject/resolve early if `signal` aborts. */
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>;
  /** Injectable jitter source in [0, 1). Default `Math.random`. */
  random?: () => number;
  /** Override the backend base URL (default: `VITE_API_BASE_URL`). */
  baseUrl?: string;
}

export type ChatStreamResult =
  | { status: "done"; done: ChatDone }
  | { status: "error"; error: ChatStreamError }
  | { status: "aborted" };

export const CHAT_PATH = "/api/v1/chat";

const DEFAULT_RETRY: Required<RetryOptions> = { maxRetries: 3, baseDelayMs: 500, maxDelayMs: 8000 };

/** Delay before retry number `attempt` (1-based): capped exponential, with up to 25% jitter. */
export function computeBackoffMs(
  attempt: number,
  retry: Required<RetryOptions>,
  random: () => number = Math.random,
): number {
  const exponential = Math.min(retry.maxDelayMs, retry.baseDelayMs * 2 ** (attempt - 1));
  return Math.min(retry.maxDelayMs, Math.round(exponential * (1 + 0.25 * random())));
}

function abortableSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const onAbort = (): void => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** Outcome of one connection attempt. */
type AttemptOutcome =
  | { kind: "done"; done: ChatDone }
  | { kind: "failed"; error: ChatStreamError; delivered: boolean }
  | { kind: "aborted" };

/**
 * Ask the assistant and stream the answer. Resolves (never rejects) with the final outcome;
 * the same outcome is also reported through the handlers as it happens.
 */
export async function streamChat(
  request: ChatRequest,
  handlers: ChatStreamHandlers = {},
  options: ChatStreamOptions = {},
): Promise<ChatStreamResult> {
  const { signal, fetchImpl = fetch, baseUrl, sleep = abortableSleep, random = Math.random } = options;
  const retry: Required<RetryOptions> = { ...DEFAULT_RETRY, ...options.retry };
  const url = buildUrl(CHAT_PATH, undefined, baseUrl);
  const counters = { tokens: 0 };

  const fail = (error: ChatStreamError): ChatStreamResult => {
    handlers.onError?.(error);
    return { status: "error", error };
  };

  for (let attempt = 0; ; attempt++) {
    if (signal?.aborted) return { status: "aborted" };
    const outcome = await runAttempt(url, request, handlers, counters, fetchImpl, signal);

    if (outcome.kind === "done") return { status: "done", done: outcome.done };
    if (outcome.kind === "aborted") return { status: "aborted" };

    const { error, delivered } = outcome;
    if (delivered) {
      // Output already reached the caller; reconnecting would start a different generation.
      return fail(error);
    }
    if (!isRetryable(error)) return fail(error);
    if (attempt >= retry.maxRetries) {
      return fail(
        new StreamError("retries_exhausted", "Could not complete the request after several attempts.", {
          attempts: attempt,
          cause: error,
        }),
      );
    }
    const delayMs = computeBackoffMs(attempt + 1, retry, random);
    handlers.onRetry?.({ attempt: attempt + 1, delayMs, error });
    await sleep(delayMs, signal);
  }
}

function isRetryable(error: ChatStreamError): boolean {
  if (error instanceof ApiError) return error.retryable;
  // A stream that ended before delivering anything is safe to re-ask; server `error` events
  // and protocol violations are not retried.
  return error.kind === "interrupted";
}

async function runAttempt(
  url: string,
  request: ChatRequest,
  handlers: ChatStreamHandlers,
  counters: { tokens: number },
  fetchImpl: typeof fetch,
  signal: AbortSignal | undefined,
): Promise<AttemptOutcome> {
  let delivered = counters.tokens > 0;
  const interrupted = (message: string, cause?: unknown): AttemptOutcome => ({
    kind: "failed",
    delivered,
    error: new StreamError("interrupted", message, { tokensDelivered: counters.tokens, cause }),
  });

  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "POST",
      headers: { Accept: "text/event-stream", "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal: signal ?? null,
    });
  } catch (error) {
    const transport = toTransportError(error, signal);
    return transport.kind === "aborted"
      ? { kind: "aborted" }
      : { kind: "failed", error: transport, delivered };
  }

  if (!response.ok) {
    return { kind: "failed", error: await toHttpError(response), delivered };
  }
  if (response.body === null) return interrupted("The server returned an empty response stream.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let finished: AttemptOutcome | null = null;

  const handleEvent = (raw: RawSseEvent): void => {
    if (finished) return; // ignore anything after the terminal event
    let event: ChatStreamEvent;
    try {
      event = parseChatEvent(raw.data);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Invalid stream event.";
      finished = {
        kind: "failed",
        delivered,
        error: new StreamError("protocol", message, { tokensDelivered: counters.tokens, cause: error }),
      };
      return;
    }
    if (event.type === "token") {
      delivered = true;
      counters.tokens++;
      handlers.onToken?.(event.token);
    } else if (event.type === "done") {
      delivered = true;
      handlers.onDone?.(event.done);
      finished = { kind: "done", done: event.done };
    } else {
      finished = {
        kind: "failed",
        delivered: true, // a server error event is terminal, never retried
        error: new StreamError("server", event.message, { tokensDelivered: counters.tokens }),
      };
    }
  };

  const parser = createSseParser(handleEvent);
  try {
    while (finished === null) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    if (finished === null) {
      parser.feed(decoder.decode()); // flush a split multi-byte sequence
      parser.end(); // dispatch the final buffered event, if any
    }
  } catch (error) {
    const transport = toTransportError(error, signal);
    if (transport.kind === "aborted") return { kind: "aborted" };
    return interrupted("The connection was lost while receiving the answer.", error);
  } finally {
    // Stop reading and release the connection (also tells the server we are gone).
    reader.cancel().catch(() => undefined);
  }

  if (signal?.aborted && finished === null) return { kind: "aborted" };
  return finished ?? interrupted("The stream ended before the answer was complete.");
}
