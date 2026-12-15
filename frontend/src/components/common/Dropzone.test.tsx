// @vitest-environment jsdom
import { cleanup, createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { DocumentResponse } from "../../api/client";
import { Dropzone } from "./Dropzone";
import { MAX_UPLOAD_BYTES } from "./fileValidation";

afterEach(cleanup);

function makeDoc(status: DocumentResponse["status"], error: string | null = null): DocumentResponse {
  return {
    id: "doc-1",
    project_id: "id-alpha",
    filename: "spec.json",
    file_type: "openapi_json",
    status,
    error_message: error,
    created_at: "2026-01-15T10:00:00Z",
    updated_at: "2026-01-15T10:00:00Z",
    completed_at: status === "READY" || status === "FAILED" ? "2026-01-15T10:00:05Z" : null,
  };
}

const RESPONSE = makeDoc("PENDING");

function makeFile(name: string, size = 12): File {
  const file = new File(["x"], name, { type: "application/octet-stream" });
  Object.defineProperty(file, "size", { value: size });
  return file;
}

const zone = () => screen.getByRole("button", { name: /upload documentation file/i });
const input = () => screen.getByTestId("dropzone-input") as HTMLInputElement;
const choose = (file: File) => fireEvent.change(input(), { target: { files: [file] } });

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("Dropzone", () => {
  it("renders the prompt, formats and size limit", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    expect(zone()).toBeTruthy();
    expect(screen.getByText(/\.json, \.yaml, \.yml, \.pdf, \.md, \.txt/)).toBeTruthy();
    expect(screen.getByText(/20\.0 MB/)).toBeTruthy();
  });

  it("opens the file picker on click and on keyboard activation", async () => {
    const click = vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(() => {});
    render(<Dropzone onUpload={vi.fn()} />);
    await userEvent.click(zone());
    expect(click).toHaveBeenCalledTimes(1);
    zone().focus();
    await userEvent.keyboard("{Enter}");
    expect(click).toHaveBeenCalledTimes(2);
    click.mockRestore();
  });

  it("accepts a valid file and shows its name and size", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    choose(makeFile("spec.yaml", 2048));
    expect(screen.getByText("spec.yaml")).toBeTruthy();
    expect(screen.getByText("2.0 KB")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("rejects unsupported extensions", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    choose(makeFile("malware.exe"));
    expect(screen.getByRole("alert").textContent).toMatch(/Unsupported file type ".exe"/);
    expect(screen.queryByText("malware.exe")).toBeNull();
  });

  it("rejects files over the size limit", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    choose(makeFile("big.pdf", MAX_UPLOAD_BYTES + 1));
    expect(screen.getByRole("alert").textContent).toMatch(/limit is 20\.0 MB/);
    expect(screen.queryByText("big.pdf")).toBeNull();
  });

  it("shows the drag-over state and clears it on leave", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    fireEvent.dragEnter(zone());
    expect(zone().getAttribute("data-dragging")).toBe("true");
    expect(screen.getByText(/drop to select file/i)).toBeTruthy();
    fireEvent.dragLeave(zone());
    expect(zone().getAttribute("data-dragging")).toBe("false");
  });

  it("selects a valid dropped file", () => {
    render(<Dropzone onUpload={vi.fn()} />);
    const drop = createEvent.drop(zone());
    Object.defineProperty(drop, "dataTransfer", { value: { files: [makeFile("notes.md")] } });
    fireEvent(zone(), drop);
    expect(screen.getByText("notes.md")).toBeTruthy();
    expect(zone().getAttribute("data-dragging")).toBe("false");
  });

  it("lets the user remove a selected file", async () => {
    render(<Dropzone onUpload={vi.fn()} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Remove spec.json" }));
    expect(screen.queryByText("spec.json")).toBeNull();
  });

  it("calls onUpload with the file and an abort signal", async () => {
    const onUpload = vi.fn().mockResolvedValue(RESPONSE);
    render(<Dropzone onUpload={onUpload} />);
    const file = makeFile("spec.json");
    choose(file);
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(onUpload).toHaveBeenCalledTimes(1));
    expect(onUpload.mock.calls[0]?.[0]).toBe(file);
    expect(onUpload.mock.calls[0]?.[1]).toBeInstanceOf(AbortSignal);
  });

  it("shows the loading state, blocks duplicate submits and supports cancel", async () => {
    const pending = deferred<DocumentResponse>();
    const onUpload = vi.fn((_file: File, signal: AbortSignal) => {
      signal.addEventListener("abort", () =>
        pending.reject(new ApiError({ kind: "aborted", message: "Request was cancelled." })),
      );
      return pending.promise;
    });
    render(<Dropzone onUpload={onUpload} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));

    expect(screen.getByRole("progressbar").hasAttribute("aria-valuenow")).toBe(false); // indeterminate
    expect(screen.getByText(/uploading… the server validates/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Upload" })).toBeNull();
    expect(onUpload).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText(/^Upload cancelled\./)).toBeTruthy());
    expect(screen.getByRole("button", { name: "Upload" })).toBeTruthy(); // file kept, can retry
  });

  it("without a status reader, a PENDING upload is reported as uploaded only, not as ready", async () => {
    render(<Dropzone onUpload={vi.fn().mockResolvedValue(RESPONSE)} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    const status = await screen.findByRole("status");
    expect(status.textContent).toMatch(/Uploaded spec\.json \(status PENDING\)/);
    expect(status.textContent).not.toMatch(/ready to search/);
  });

  it("polls the document status through PARSING and INDEXING until READY", async () => {
    const fetchStatus = vi
      .fn()
      .mockResolvedValueOnce(makeDoc("PARSING"))
      .mockResolvedValueOnce(makeDoc("INDEXING"))
      .mockResolvedValueOnce(makeDoc("READY"));
    render(<Dropzone onUpload={vi.fn().mockResolvedValue(RESPONSE)} fetchStatus={fetchStatus} pollIntervalMs={1} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));

    expect((await screen.findByRole("status")).textContent).toMatch(/is processed and ready to search/);
    expect(fetchStatus).toHaveBeenCalledTimes(3);
    expect(fetchStatus.mock.calls[0]?.[0]).toBe("doc-1");
    expect(document.querySelectorAll('li[data-state="done"]').length).toBe(5);
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("100");
  });

  it("shows the server's failure reason, and where processing stopped, when ingestion FAILS", async () => {
    const fetchStatus = vi
      .fn()
      .mockResolvedValueOnce(makeDoc("INDEXING"))
      .mockResolvedValueOnce(makeDoc("FAILED", "embedding provider returned HTTP 500"));
    render(<Dropzone onUpload={vi.fn().mockResolvedValue(RESPONSE)} fetchStatus={fetchStatus} pollIntervalMs={1} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Processing failed: embedding provider returned HTTP 500/);
    expect(document.querySelector('li[data-state="failed"]')?.textContent).toMatch(/Indexing/);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("reports an immediately FAILED document without polling", async () => {
    const fetchStatus = vi.fn();
    render(
      <Dropzone onUpload={vi.fn().mockResolvedValue(makeDoc("FAILED", "bad spec"))} fetchStatus={fetchStatus} />,
    );
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/bad spec/);
    expect(fetchStatus).not.toHaveBeenCalled();
  });

  it("surfaces a polling error as a failure", async () => {
    const fetchStatus = vi.fn().mockRejectedValue(new ApiError({ kind: "network", message: "Could not reach the server." }));
    render(<Dropzone onUpload={vi.fn().mockResolvedValue(RESPONSE)} fetchStatus={fetchStatus} pollIntervalMs={1} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Could not reach the server/);
  });

  it("cancelling during processing stops polling", async () => {
    const fetchStatus = vi.fn().mockResolvedValue(makeDoc("PARSING"));
    render(<Dropzone onUpload={vi.fn().mockResolvedValue(RESPONSE)} fetchStatus={fetchStatus} pollIntervalMs={20} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.getByText(/^Upload cancelled\./)).toBeTruthy());
    const calls = fetchStatus.mock.calls.length;
    await new Promise((r) => setTimeout(r, 60));
    expect(fetchStatus.mock.calls.length).toBe(calls);
  });

  it("shows backend upload errors and allows retry", async () => {
    const onUpload = vi
      .fn()
      .mockRejectedValueOnce(new ApiError({ kind: "http", status: 400, message: "File is not valid JSON." }))
      .mockResolvedValueOnce(RESPONSE);
    render(<Dropzone onUpload={onUpload} />);
    choose(makeFile("spec.json"));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/File is not valid JSON/);
    expect(document.querySelector('li[data-state="failed"]')).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Retry upload" }));
    await screen.findByRole("status");
    expect(onUpload).toHaveBeenCalledTimes(2);
  });

  it("is inert when disabled and explains why", () => {
    render(<Dropzone onUpload={vi.fn()} disabled disabledReason="Select a project first." />);
    expect(screen.getByText("Select a project first.")).toBeTruthy();
    expect(zone().getAttribute("aria-disabled")).toBe("true");
    expect(input().disabled).toBe(true);
  });
});
