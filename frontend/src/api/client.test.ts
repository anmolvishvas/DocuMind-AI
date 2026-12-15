import { describe, expect, it, vi } from "vitest";

import { api, ApiError, buildUrl, getDocument, uploadDocument } from "./client";

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("api client", () => {
  it("builds URLs from the base URL and query", () => {
    expect(buildUrl("/api/v1/x", { a: 1, b: undefined, c: "z" }, "http://h")).toBe("http://h/api/v1/x?a=1&c=z");
    expect(buildUrl("health", undefined, "")).toBe("/health");
  });

  it("sends JSON bodies with a JSON content type and parses the response", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(200, { ok: true }));
    expect(await api.post<{ ok: boolean }>("/p", { a: 1 }, { fetchImpl })).toEqual({ ok: true });
    const init = fetchImpl.mock.calls[0]?.[1];
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe('{"a":1}');
    expect(init?.headers).toMatchObject({ "Content-Type": "application/json" });
  });

  it.each(["get", "delete"] as const)("supports %s without a body", async (m) => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(200, {}));
    await api[m]("/p", { fetchImpl });
    expect(fetchImpl.mock.calls[0]?.[1]?.method).toBe(m.toUpperCase());
    expect(fetchImpl.mock.calls[0]?.[1]?.body).toBeUndefined();
  });

  it.each(["put", "patch"] as const)("supports %s", async (m) => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(200, {}));
    await api[m]("/p", { a: 1 }, { fetchImpl });
    expect(fetchImpl.mock.calls[0]?.[1]?.method).toBe(m.toUpperCase());
  });

  it("sends FormData without a Content-Type header", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(201, {}));
    const form = new FormData();
    form.append("file", new File(["abc"], "a.yaml"));
    await api.post("/api/v1/documents/upload", form, { fetchImpl });
    const init = fetchImpl.mock.calls[0]?.[1];
    expect(init?.body).toBe(form);
    expect(JSON.stringify(init?.headers)).not.toMatch(/content-type/i);
  });

  it("returns undefined for empty bodies", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 204 }));
    expect(await api.delete("/p", { fetchImpl })).toBeUndefined();
  });

  it("maps backend error bodies, including 422 details", async () => {
    const body = { error: "Request validation failed", code: "VALIDATION_ERROR", correlation_id: "cid", details: [{ loc: ["query"] }] };
    const fetchImpl = vi.fn<typeof fetch>(async () => json(422, body));
    const error = await api.post("/p", {}, { fetchImpl }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ kind: "http", status: 422, code: "VALIDATION_ERROR", correlationId: "cid", details: body.details });
  });

  it.each([400, 401, 403, 404, 500])("maps HTTP %i with a non-JSON body to a status-based error", async (status) => {
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response("<html>bad</html>", { status, statusText: "Nope" }));
    const error = (await api.get("/p", { fetchImpl }).catch((e: unknown) => e)) as ApiError;
    expect(error).toMatchObject({ kind: "http", status, message: "Nope" });
  });

  it("flags network failures, aborts and invalid JSON distinctly", async () => {
    const net = (await api
      .get("/p", { fetchImpl: async () => { throw new TypeError("Failed to fetch"); } })
      .catch((e: unknown) => e)) as ApiError;
    expect(net).toMatchObject({ kind: "network", retryable: true });

    const controller = new AbortController();
    controller.abort();
    const aborted = (await api
      .get("/p", { signal: controller.signal, fetchImpl: async () => { throw new DOMException("x", "AbortError"); } })
      .catch((e: unknown) => e)) as ApiError;
    expect(aborted.kind).toBe("aborted");

    const bad = (await api.get("/p", { fetchImpl: async () => new Response("{nope", { status: 200 }) }).catch((e: unknown) => e)) as ApiError;
    expect(bad.kind).toBe("parse");
  });
});

describe("document endpoints", () => {
  it("uploadDocument sends the file and the project id as multipart fields", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(201, {}));
    vi.stubGlobal("fetch", fetchImpl);
    try {
      await uploadDocument(new File(["abc"], "a.yaml"), "proj-1");
    } finally {
      vi.unstubAllGlobals();
    }
    const init = fetchImpl.mock.calls[0]?.[1];
    expect(String(fetchImpl.mock.calls[0]?.[0])).toMatch(/\/api\/v1\/documents\/upload$/);
    const form = init?.body as FormData;
    expect(form.get("project_id")).toBe("proj-1");
    expect((form.get("file") as File).name).toBe("a.yaml");
  });

  it("getDocument requests the document by its encoded id", async () => {
    const fetchImpl = vi.fn<typeof fetch>(async () => json(200, { id: "d/1", status: "READY" }));
    vi.stubGlobal("fetch", fetchImpl);
    try {
      expect((await getDocument("d/1")).status).toBe("READY");
    } finally {
      vi.unstubAllGlobals();
    }
    expect(String(fetchImpl.mock.calls[0]?.[0])).toMatch(/\/api\/v1\/documents\/d%2F1$/);
  });
});
