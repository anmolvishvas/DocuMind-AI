import { describe, expect, it, vi } from "vitest";

import { ApiError } from "./client";
import {
  computeBackoffMs,
  createSseParser,
  parseChatEvent,
  streamChat,
  StreamError,
  type ChatStreamHandlers,
  type RawSseEvent,
} from "./sse";

function parse(...chunks: string[]): RawSseEvent[] {
  const events: RawSseEvent[] = [];
  const parser = createSseParser((e) => events.push(e));
  for (const c of chunks) parser.feed(c);
  parser.end();
  return events;
}

describe("createSseParser", () => {
  it("parses a single event", () => {
    expect(parse('data: {"token":"hi"}\n\n')).toEqual([{ event: "message", data: '{"token":"hi"}', id: "" }]);
  });

  it("parses multiple events in one chunk", () => {
    const events = parse("data: a\n\ndata: b\n\ndata: c\n\n");
    expect(events.map((e) => e.data)).toEqual(["a", "b", "c"]);
  });

  it("handles an event split across chunks, even mid-line and mid-field", () => {
    expect(parse("da", "ta: hel", "lo\n", "\nda", "ta: x\n\n").map((e) => e.data)).toEqual(["hello", "x"]);
  });

  it("joins multiline data fields with \\n", () => {
    expect(parse("data: one\ndata: two\ndata:three\n\n")[0]?.data).toBe("one\ntwo\nthree");
  });

  it("handles CRLF, lone CR, and a CRLF split between chunks", () => {
    expect(parse("data: a\r\n\r\ndata: b\r\r").map((e) => e.data)).toEqual(["a", "b"]);
    expect(parse("data: a\r", "\n\r", "\ndata: b\n\n").map((e) => e.data)).toEqual(["a", "b"]);
  });

  it("ignores comments and unknown fields, and reads event/id/retry", () => {
    const events = parse(": keep-alive\nfoo: bar\nevent: ping\nid: 7\nretry: 1500\ndata: x\n\n");
    expect(events).toEqual([{ event: "ping", data: "x", id: "7", retry: 1500 }]);
    expect(parse(": only a comment\n\n\n\n")).toEqual([]);
  });

  it("dispatches an empty data field as an empty string but not a data-less event", () => {
    expect(parse("data:\n\n")[0]?.data).toBe("");
    expect(parse("event: x\n\n")).toEqual([]);
  });

  it("processes the final buffered event when the stream closes without a blank line", () => {
    expect(parse('data: {"done":true}').map((e) => e.data)).toEqual(['{"done":true}']);
    expect(parse("data: a\n\ndata: b\n").map((e) => e.data)).toEqual(["a", "b"]);
  });

  it("strips a leading BOM", () => {
    expect(parse("﻿data: a\n\n")[0]?.data).toBe("a");
  });
});

describe("parseChatEvent (backend contract)", () => {
  it("decodes token, done and error events", () => {
    expect(parseChatEvent('{"token":"Hel"}')).toEqual({ type: "token", token: "Hel" });
    expect(parseChatEvent('{"error":"The AI service is busy right now. Please try again shortly."}')).toEqual({
      type: "error",
      message: "The AI service is busy right now. Please try again shortly.",
    });
    const citation = {
      document_id: "d1",
      document_filename: "api.yaml",
      http_method: "GET",
      route_path: "/pets",
      chunk_id: "c1",
    };
    expect(
      parseChatEvent(
        JSON.stringify({
          done: true,
          usage: { prompt_tokens: 1, completion_tokens: 2, total_tokens: 3 },
          citations: [citation],
        }),
      ),
    ).toEqual({
      type: "done",
      done: { done: true, usage: { prompt_tokens: 1, completion_tokens: 2, total_tokens: 3 }, citations: [citation] },
    });
    expect(parseChatEvent('{"done":true,"usage":null,"citations":[]}')).toMatchObject({
      type: "done",
      done: { usage: null, citations: [] },
    });
  });

  it("keeps an empty-string token (valid delta)", () => {
    expect(parseChatEvent('{"token":""}')).toEqual({ type: "token", token: "" });
  });

  it("rejects malformed JSON, unknown shapes and bad citations", () => {
    expect(() => parseChatEvent("{not json")).toThrow(/not valid JSON/);
    expect(() => parseChatEvent("[1]")).toThrow(/Unexpected/);
    expect(() => parseChatEvent('{"hello":1}')).toThrow(/Unexpected/);
    expect(() => parseChatEvent('{"done":true,"citations":[{"x":1}]}')).toThrow(/citation/);
    expect(() => parseChatEvent('{"done":true,"usage":{"prompt_tokens":"a"}}')).toThrow(/Malformed/);
  });
});

// --- streamChat -----------------------------------------------------------------------------

const enc = new TextEncoder();
const frame = (payload: unknown): string => `data: ${JSON.stringify(payload)}\n\n`;
const DONE = frame({ done: true, usage: null, citations: [] });

/** A Response whose body emits the given chunks; a chunk that is an Error makes the stream fail. */
function sseResponse(chunks: Array<string | Error>, status = 200): Response {
  let i = 0;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      const c = chunks[i++];
      if (c === undefined) controller.close();
      else if (c instanceof Error) controller.error(c);
      else controller.enqueue(enc.encode(c));
    },
  }, { highWaterMark: 0 });
  return new Response(stream, { status, headers: { "Content-Type": "text/event-stream" } });
}

const jsonError = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function setup(responses: Array<() => Response | Promise<Response>>) {
  const queue = [...responses];
  const fetchImpl = vi.fn<typeof fetch>(async () => {
    const next = queue.shift();
    if (!next) throw new Error("unexpected extra fetch");
    return next();
  });
  const tokens: string[] = [];
  const handlers = {
    onToken: vi.fn((t: string) => void tokens.push(t)),
    onDone: vi.fn(),
    onError: vi.fn(),
    onRetry: vi.fn(),
  } satisfies ChatStreamHandlers;
  const sleep = vi.fn(async () => undefined);
  const options = { fetchImpl, sleep, random: () => 0, baseUrl: "http://api.test" };
  return { fetchImpl, tokens, handlers, sleep, options };
}

const REQUEST = { query: "How do I list pets?", project_id: "p1" };

describe("streamChat", () => {
  it("POSTs JSON to the configured base URL and delivers tokens incrementally, then done", async () => {
    const t = setup([
      () => sseResponse([frame({ token: "Hel" }), frame({ token: "lo" }), frame({ done: true, usage: null, citations: [] })]),
    ]);
    const result = await streamChat(REQUEST, t.handlers, t.options);

    expect(result.status).toBe("done");
    expect(t.tokens).toEqual(["Hel", "lo"]);
    expect(t.handlers.onDone).toHaveBeenCalledTimes(1);
    expect(t.handlers.onError).not.toHaveBeenCalled();
    const [url, init] = t.fetchImpl.mock.calls[0] ?? [];
    expect(url).toBe("http://api.test/api/v1/chat");
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(JSON.stringify(REQUEST));
  });

  it("delivers citations and usage in the done event", async () => {
    const citation = { document_id: "d", document_filename: "f", http_method: null, route_path: null, chunk_id: "c" };
    const usage = { prompt_tokens: 5, completion_tokens: 6, total_tokens: 11 };
    const t = setup([() => sseResponse([frame({ token: "x" }), frame({ done: true, usage, citations: [citation] })])]);
    await streamChat(REQUEST, t.handlers, t.options);
    expect(t.handlers.onDone).toHaveBeenCalledWith({ done: true, usage, citations: [citation] });
  });

  it("handles events split across network chunks, including inside a UTF-8 character", async () => {
    const bytes = enc.encode(frame({ token: "héllo" }) + DONE);
    const cut = bytes.indexOf(0xc3) + 1; // between the two bytes of "é"
    const stream = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(bytes.slice(0, cut));
        c.enqueue(bytes.slice(cut, cut + 5));
        c.enqueue(bytes.slice(cut + 5));
        c.close();
      },
    });
    const t = setup([() => new Response(stream, { status: 200 })]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("done");
    expect(t.tokens).toEqual(["héllo"]);
  });

  it("processes a final done event that has no trailing blank line", async () => {
    const t = setup([() => sseResponse([frame({ token: "a" }), 'data: {"done":true,"usage":null,"citations":[]}'])]);
    expect((await streamChat(REQUEST, t.handlers, t.options)).status).toBe("done");
  });

  it("reports a server error event without retrying", async () => {
    const t = setup([() => sseResponse([frame({ error: "The AI service is busy right now. Please try again shortly." })])]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("error");
    const error = t.handlers.onError.mock.calls[0]?.[0] as StreamError;
    expect(error).toBeInstanceOf(StreamError);
    expect(error.kind).toBe("server");
    expect(error.message).toMatch(/busy/);
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("reports malformed JSON as a protocol error and stops, keeping earlier tokens", async () => {
    const t = setup([() => sseResponse([frame({ token: "a" }), "data: {oops\n\n", frame({ token: "never" })])]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("error");
    expect((t.handlers.onError.mock.calls[0]?.[0] as StreamError).kind).toBe("protocol");
    expect(t.tokens).toEqual(["a"]);
  });

  it.each([400, 401, 403, 404, 422])("does not retry HTTP %i and exposes the backend error body", async (status) => {
    const body = { error: "Project not found.", code: "PROJECT_NOT_FOUND", correlation_id: "abc", details: [{ field: "query" }] };
    const t = setup([() => jsonError(status, body)]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("error");
    const error = t.handlers.onError.mock.calls[0]?.[0] as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ kind: "http", status, code: "PROJECT_NOT_FOUND", correlationId: "abc", message: "Project not found." });
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
    expect(t.sleep).not.toHaveBeenCalled();
  });

  it("reconnects with exponential backoff on 503 and network errors before any output", async () => {
    const t = setup([
      () => jsonError(503, { error: "busy", code: "LLM_RATE_LIMITED" }),
      () => {
        throw new TypeError("Failed to fetch");
      },
      () => sseResponse([frame({ token: "ok" }), DONE]),
    ]);
    const result = await streamChat(REQUEST, t.handlers, { ...t.options, retry: { baseDelayMs: 100, maxDelayMs: 150 } });
    expect(result.status).toBe("done");
    expect(t.fetchImpl).toHaveBeenCalledTimes(3);
    expect(t.sleep.mock.calls.map((c) => (c as unknown[])[0])).toEqual([100, 150]);
    expect(t.handlers.onRetry).toHaveBeenCalledTimes(2);
    expect(t.tokens).toEqual(["ok"]);
  });

  it("gives up after maxRetries with retries_exhausted", async () => {
    const t = setup([() => jsonError(502, { error: "x", code: "LLM_ERROR" }), () => jsonError(502, { error: "x", code: "LLM_ERROR" }), () => jsonError(502, { error: "x", code: "LLM_ERROR" })]);
    const result = await streamChat(REQUEST, t.handlers, { ...t.options, retry: { maxRetries: 2 } });
    expect(result.status).toBe("error");
    const error = t.handlers.onError.mock.calls[0]?.[0] as StreamError;
    expect(error.kind).toBe("retries_exhausted");
    expect(error.attempts).toBe(2);
    expect(error.cause).toBeInstanceOf(ApiError);
    expect(t.fetchImpl).toHaveBeenCalledTimes(3);
    expect(t.handlers.onError).toHaveBeenCalledTimes(1);
  });

  it("retries a stream that closes before delivering anything", async () => {
    const t = setup([() => sseResponse([": hi\n\n"]), () => sseResponse([frame({ token: "a" }), DONE])]);
    expect((await streamChat(REQUEST, t.handlers, t.options)).status).toBe("done");
    expect(t.fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("does NOT reconnect after tokens were delivered (no replay): no duplicates, interrupted error", async () => {
    const t = setup([
      () => sseResponse([frame({ token: "Hel" }), frame({ token: "lo" }), new Error("connection reset")]),
      () => sseResponse([frame({ token: "Hel" }), frame({ token: "lo" }), DONE]), // must never be requested
    ]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("error");
    const error = t.handlers.onError.mock.calls[0]?.[0] as StreamError;
    expect(error.kind).toBe("interrupted");
    expect(error.tokensDelivered).toBe(2);
    expect(t.tokens).toEqual(["Hel", "lo"]);
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("reports a stream that ends after tokens but without done as interrupted", async () => {
    const t = setup([() => sseResponse([frame({ token: "a" })])]);
    const result = await streamChat(REQUEST, t.handlers, t.options);
    expect(result.status).toBe("error");
    expect((t.handlers.onError.mock.calls[0]?.[0] as StreamError).kind).toBe("interrupted");
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("cancels mid-stream: stops delivering tokens, no error callback, no retry", async () => {
    const controller = new AbortController();
    let streamController!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        streamController = c;
      },
    });
    const t = setup([() => new Response(body, { status: 200 })]);
    const pending = streamChat(
      REQUEST,
      { ...t.handlers, onToken: (tok) => { t.tokens.push(tok); controller.abort(); } },
      { ...t.options, signal: controller.signal },
    );
    streamController.enqueue(enc.encode(frame({ token: "a" })));
    // fetch mocks ignore signals, so emulate the browser erroring the body on abort
    controller.signal.addEventListener("abort", () => streamController.error(new DOMException("Aborted", "AbortError")));
    expect(await pending).toEqual({ status: "aborted" });
    expect(t.tokens).toEqual(["a"]);
    expect(t.handlers.onError).not.toHaveBeenCalled();
    expect(t.fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("does not connect when already aborted, and stops retrying when aborted during backoff", async () => {
    const pre = new AbortController();
    pre.abort();
    const t1 = setup([]);
    expect(await streamChat(REQUEST, t1.handlers, { ...t1.options, signal: pre.signal })).toEqual({ status: "aborted" });
    expect(t1.fetchImpl).not.toHaveBeenCalled();

    const controller = new AbortController();
    const t2 = setup([() => jsonError(503, { error: "busy", code: "X" }), () => sseResponse([DONE])]);
    const sleep = vi.fn(async () => controller.abort());
    expect(await streamChat(REQUEST, t2.handlers, { ...t2.options, sleep, signal: controller.signal })).toEqual({ status: "aborted" });
    expect(t2.fetchImpl).toHaveBeenCalledTimes(1);
    expect(t2.handlers.onError).not.toHaveBeenCalled();
  });

  it("treats a fetch rejected by an abort as aborted", async () => {
    const controller = new AbortController();
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      controller.abort();
      throw new DOMException("Aborted", "AbortError");
    });
    const result = await streamChat(REQUEST, {}, { fetchImpl, signal: controller.signal, baseUrl: "" });
    expect(result).toEqual({ status: "aborted" });
  });
});

describe("computeBackoffMs", () => {
  const retry = { maxRetries: 5, baseDelayMs: 500, maxDelayMs: 4000 };
  it("doubles and caps, with bounded jitter", () => {
    expect([1, 2, 3, 4, 5].map((n) => computeBackoffMs(n, retry, () => 0))).toEqual([500, 1000, 2000, 4000, 4000]);
    expect(computeBackoffMs(1, retry, () => 0.999)).toBeLessThanOrEqual(625);
    expect(computeBackoffMs(5, retry, () => 0.999)).toBe(4000);
  });
});
