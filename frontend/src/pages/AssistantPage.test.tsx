// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import * as chunksApi from "../api/chunks";
import * as projectsApi from "../api/projects";
import type { ChunkSource } from "../types/chat";
import AssistantPage from "./AssistantPage";

vi.mock("../api/projects", () => ({ listProjects: vi.fn(), createProject: vi.fn() }));
vi.mock("../api/chunks", () => ({ getChunk: vi.fn() }));

const listProjects = vi.mocked(projectsApi.listProjects);
const getChunk = vi.mocked(chunksApi.getChunk);
const fetchMock = vi.fn<typeof fetch>();

const enc = new TextEncoder();
const event = (payload: unknown): string => `data: ${JSON.stringify(payload)}\n\n`;
const sseResponse = (chunks: string[]): Response =>
  new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const c of chunks) controller.enqueue(enc.encode(c));
        controller.close();
      },
    }),
    { status: 200, headers: { "Content-Type": "text/event-stream" } },
  );

const CITE_A = { document_id: "d1", document_filename: "pets.yaml", http_method: "GET", route_path: "/pets", chunk_id: "chunk-a" };
const CITE_B = { document_id: "d1", document_filename: "pets.yaml", http_method: "POST", route_path: "/pets", chunk_id: "chunk-b" };
const CHUNKS: Record<string, ChunkSource> = {
  "chunk-a": { ...CITE_A, content: "GET /pets lists every pet." },
  "chunk-b": { ...CITE_B, content: "POST /pets creates a pet." },
};

const DONE = event({ done: true, usage: null, citations: [CITE_A, CITE_B, CITE_A] });

beforeEach(() => {
  listProjects.mockReset().mockResolvedValue([{ id: "p1", name: "Pets API" }]);
  getChunk.mockReset().mockImplementation(async (_p, id) => {
    const chunk = CHUNKS[id];
    if (!chunk) throw new ApiError({ kind: "http", status: 404, message: "Not found" });
    return chunk;
  });
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function ask(user: ReturnType<typeof userEvent.setup>, text: string): Promise<void> {
  await user.type(await screen.findByRole("textbox", { name: "Ask a question" }), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
}
const messages = () => within(screen.getByRole("log", { name: "Messages" }));

describe("AssistantPage", () => {
  it("renders the initial interface", async () => {
    render(<AssistantPage />);
    expect(screen.getByRole("heading", { name: "AI Documentation Assistant" })).toBeTruthy();
    const box = await screen.findByRole("textbox", { name: "Ask a question" });
    expect(screen.getByText(/Ask a question about this project/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.setup().type(box, "hi");
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("sends the question and streams events split across chunks and batched together", async () => {
    const user = userEvent.setup();
    const whole = event({ token: "Hello " }) + event({ token: "wor" }) + event({ token: "ld" }) + DONE;
    // cut mid-event and mid-line to exercise the incremental parser
    fetchMock.mockResolvedValue(sseResponse([whole.slice(0, 20), whole.slice(20, 70), whole.slice(70)]));
    render(<AssistantPage />);
    await ask(user, "What is /pets?");

    await waitFor(() => expect(messages().getByRole("article", { name: "Assistant message" }).textContent).toContain("Hello world"));
    const articles = messages().getAllByRole("article");
    expect(articles.map((a) => a.getAttribute("data-role"))).toEqual(["user", "assistant"]);
    expect(articles[0]?.textContent).toContain("What is /pets?");

    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("/api/v1/chat");
    expect(JSON.parse(String(init?.body))).toEqual({ query: "What is /pets?", project_id: "p1" });
    expect((screen.getByRole("textbox", { name: "Ask a question" }) as HTMLTextAreaElement).value).toBe("");
  });

  it("updates one assistant message progressively", async () => {
    const user = userEvent.setup();
    let push!: (s: string) => void;
    let close!: () => void;
    fetchMock.mockResolvedValue(
      new Response(new ReadableStream<Uint8Array>({ start(c) { push = (s) => c.enqueue(enc.encode(s)); close = () => c.close(); } }), { status: 200 }),
    );
    render(<AssistantPage />);
    await ask(user, "q");
    await waitFor(() => expect(messages().getByRole("status").textContent).toContain("Thinking"));
    push(event({ token: "Par" }));
    await waitFor(() => expect(messages().getByRole("article", { name: "Assistant message" }).textContent).toContain("Par"));
    expect(screen.getByRole("button", { name: "Stop generating" })).toBeTruthy();
    push(event({ token: "tial" }));
    await waitFor(() => expect(messages().getAllByRole("article")).toHaveLength(2));
    await waitFor(() => expect(messages().getByRole("article", { name: "Assistant message" }).textContent).toContain("Partial"));
    push(DONE);
    close();
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeTruthy());
  });

  it("shows deduplicated citations after completion and opens the exact chunk, switching between them", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(sseResponse([event({ token: "See [Doc: pets.yaml | Route: GET /pets]" }), DONE]));
    render(<AssistantPage />);
    await ask(user, "q");

    const group = await screen.findByRole("group", { name: "Sources" });
    const chips = within(group).getAllByRole("button");
    expect(chips).toHaveLength(2); // CITE_A appeared twice, shown once
    expect(messages().getByRole("article", { name: "Assistant message" }).textContent).not.toContain("[Doc:");

    await user.click(chips[0]!);
    const drawer = await screen.findByRole("complementary", { name: "Source context" });
    await waitFor(() => expect(within(drawer).getByTestId("source-chunk").textContent).toBe("GET /pets lists every pet."));
    expect(within(drawer).getByTestId("source-chunk").getAttribute("data-chunk-id")).toBe("chunk-a");
    expect(getChunk).toHaveBeenCalledWith("p1", "chunk-a", expect.anything());
    expect(drawer.textContent).toContain("pets.yaml");
    expect(drawer.textContent).toContain("/pets");
    expect(chips[0]?.getAttribute("aria-pressed")).toBe("true");

    await user.click(within(group).getAllByRole("button")[1]!);
    await waitFor(() => expect(within(drawer).getByTestId("source-chunk").textContent).toBe("POST /pets creates a pet."));
    expect(within(group).getAllByRole("button")[1]?.getAttribute("aria-pressed")).toBe("true");
    expect(within(group).getAllByRole("button")[0]?.getAttribute("aria-pressed")).toBe("false");
    expect(messages().getAllByRole("article")).toHaveLength(2); // chat untouched

    await user.click(within(drawer).getByRole("button", { name: "Close source panel" }));
    expect(screen.queryByRole("complementary", { name: "Source context" })).toBeNull();
  });

  it("says so (and invents nothing) when the chunk cannot be loaded", async () => {
    const user = userEvent.setup();
    getChunk.mockRejectedValue(new ApiError({ kind: "http", status: 404, message: "Not found" }));
    fetchMock.mockResolvedValue(sseResponse([event({ token: "x" }), DONE]));
    render(<AssistantPage />);
    await ask(user, "q");
    await user.click(within(await screen.findByRole("group", { name: "Sources" })).getAllByRole("button")[0]!);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be found");
    expect(screen.queryByTestId("source-chunk")).toBeNull();
  });

  it("keeps partial text and shows the error when the stream reports one", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(sseResponse([event({ token: "Half an ans" }), event({ error: "The model failed." })]));
    render(<AssistantPage />);
    await ask(user, "q");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The model failed.");
    expect(messages().getByRole("article", { name: "Assistant message" }).textContent).toContain("Half an ans");
    expect(screen.getByRole("button", { name: "Send" })).toBeTruthy(); // usable again
  });

  it("reports an interrupted connection after output began", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(sseResponse([event({ token: "Cut" })])); // closes without `done`
    render(<AssistantPage />);
    await ask(user, "q");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("may be incomplete");
    expect(fetchMock).toHaveBeenCalledTimes(1); // no duplicate generation
  });

  it("shows an HTTP failure from the backend", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ error: "Project not found", code: "NOT_FOUND" }), { status: 404, headers: { "Content-Type": "application/json" } }));
    render(<AssistantPage />);
    await ask(user, "q");
    expect((await screen.findByRole("alert")).textContent).toContain("Project not found");
  });

  it("supports Enter to send, Shift+Enter for a newline, and keeps earlier turns", async () => {
    const user = userEvent.setup();
    fetchMock
      .mockResolvedValueOnce(sseResponse([event({ token: "First answer" }), event({ done: true, usage: null, citations: [] })]))
      .mockResolvedValueOnce(sseResponse([event({ token: "Second answer" }), event({ done: true, usage: null, citations: [] })]));
    render(<AssistantPage />);
    const box = (await screen.findByRole("textbox", { name: "Ask a question" })) as HTMLTextAreaElement;

    await user.type(box, "line1{Shift>}{Enter}{/Shift}line2");
    expect(box.value).toBe("line1\nline2");
    expect(fetchMock).not.toHaveBeenCalled();
    await user.type(box, "{Enter}");
    await waitFor(() => expect(messages().getByText("First answer")).toBeTruthy());
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)).query).toBe("line1\nline2");

    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeTruthy());
    await user.type(box, "again{Enter}");
    await waitFor(() => expect(messages().getByText("Second answer")).toBeTruthy());
    expect(messages().getAllByRole("article").map((a) => a.getAttribute("data-role"))).toEqual(["user", "assistant", "user", "assistant"]);
    expect(messages().getByText("First answer")).toBeTruthy();
  });

  it("does not send an empty question", async () => {
    const user = userEvent.setup();
    render(<AssistantPage />);
    const box = await screen.findByRole("textbox", { name: "Ask a question" });
    await user.type(box, "   {Enter}");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
