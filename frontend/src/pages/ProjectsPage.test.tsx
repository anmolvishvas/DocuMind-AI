// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { DocumentResponse } from "../api/client";
import * as client from "../api/client";
import * as projectsApi from "../api/projects";
import type { Project } from "../types/project";
import ProjectsPage from "./ProjectsPage";

vi.mock("../api/projects", () => ({ listProjects: vi.fn(), createProject: vi.fn() }));
vi.mock("../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/client")>()),
  uploadDocument: vi.fn(),
}));

const listProjects = vi.mocked(projectsApi.listProjects);
const createProject = vi.mocked(projectsApi.createProject);
const uploadDocument = vi.mocked(client.uploadDocument);

const ALPHA: Project = { id: "id-alpha", name: "Alpha API", created_at: "2026-01-15T10:00:00Z" };
const BETA: Project = { id: "id-beta", name: "Beta API" };
const UPLOADED: DocumentResponse = {
  id: "doc-1",
  project_id: "id-alpha",
  filename: "spec.json",
  file_type: "openapi_json",
  status: "READY",
  error_message: null,
  created_at: "2026-01-15T10:00:00Z",
  updated_at: "2026-01-15T10:00:05Z",
  completed_at: "2026-01-15T10:00:05Z",
};

beforeEach(() => {
  listProjects.mockReset();
  createProject.mockReset();
  uploadDocument.mockReset();
});
afterEach(cleanup);

describe("ProjectsPage", () => {
  it("loads projects from the API", async () => {
    listProjects.mockResolvedValue([ALPHA]);
    render(<ProjectsPage />);
    await screen.findByText("Alpha API");
    expect(listProjects).toHaveBeenCalledTimes(1);
    expect(listProjects.mock.calls[0]?.[0]).toBeInstanceOf(AbortSignal);
  });

  it("shows a loading state while fetching", () => {
    listProjects.mockReturnValue(new Promise(() => {}));
    render(<ProjectsPage />);
    expect(screen.getByRole("status", { name: "Loading projects" })).toBeTruthy();
  });

  it("shows the empty state", async () => {
    listProjects.mockResolvedValue([]);
    render(<ProjectsPage />);
    expect(await screen.findByText("No projects yet")).toBeTruthy();
  });

  it("renders projects with only the metadata the API provides", async () => {
    listProjects.mockResolvedValue([ALPHA, BETA]);
    render(<ProjectsPage />);
    await screen.findByText("Alpha API");
    expect(screen.getByText("Beta API")).toBeTruthy();
    expect(screen.getByText("id-alpha")).toBeTruthy();
    expect(screen.getAllByText(/^Created /).length).toBe(1); // Beta has no created_at
  });

  it("opens the Create Project dialog", async () => {
    listProjects.mockResolvedValue([]);
    render(<ProjectsPage />);
    await screen.findByText("No projects yet");
    await userEvent.click(screen.getByRole("button", { name: "Create Project" }));
    expect(screen.getByRole("dialog", { name: "Create project" })).toBeTruthy();
  });

  it("rejects an empty project name without calling the API", async () => {
    listProjects.mockResolvedValue([]);
    render(<ProjectsPage />);
    await screen.findByText("No projects yet");
    await userEvent.click(screen.getByRole("button", { name: "Create Project" }));
    await userEvent.type(screen.getByLabelText("Project name"), "   ");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(screen.getByRole("alert").textContent).toMatch(/name is required/i);
    expect(createProject).not.toHaveBeenCalled();
  });

  it("creates a project via the API and refreshes the list", async () => {
    listProjects.mockResolvedValueOnce([]).mockResolvedValueOnce([ALPHA]);
    createProject.mockResolvedValue(ALPHA);
    render(<ProjectsPage />);
    await screen.findByText("No projects yet");
    await userEvent.click(screen.getByRole("button", { name: "Create Project" }));
    await userEvent.type(screen.getByLabelText("Project name"), "  Alpha API ");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));

    await screen.findByRole("button", { name: /Alpha API/ });
    expect(createProject).toHaveBeenCalledWith("Alpha API", expect.any(AbortSignal));
    expect(listProjects).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("status").textContent).toMatch(/Project "Alpha API" created/);
    expect(screen.getByRole("button", { name: /Alpha API/ }).getAttribute("aria-pressed")).toBe("true");
  });

  it("shows list errors with the server's message", async () => {
    listProjects.mockRejectedValue(new ApiError({ kind: "http", status: 500, message: "Failed to list projects." }));
    render(<ProjectsPage />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/Could not load projects: Failed to list projects\./);
  });

  it("shows creation errors in the dialog and keeps it open", async () => {
    listProjects.mockResolvedValue([]);
    createProject.mockRejectedValue(new ApiError({ kind: "network", message: "Could not reach the server." }));
    render(<ProjectsPage />);
    await screen.findByText("No projects yet");
    await userEvent.click(screen.getByRole("button", { name: "Create Project" }));
    await userEvent.type(screen.getByLabelText("Project name"), "X");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    const dialog = screen.getByRole("dialog");
    expect((await within(dialog).findByRole("alert")).textContent).toMatch(/Could not reach the server/);
  });

  it("makes a clicked project active and enables uploads", async () => {
    listProjects.mockResolvedValue([ALPHA, BETA]);
    render(<ProjectsPage />);
    await screen.findByText("Alpha API");
    expect((screen.getByTestId("dropzone-input") as HTMLInputElement).disabled).toBe(true);

    await userEvent.click(screen.getByRole("button", { name: /Beta API/ }));
    expect(screen.getByRole("button", { name: /Beta API/ }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: /Alpha API/ }).getAttribute("aria-pressed")).toBe("false");
    expect((screen.getByTestId("dropzone-input") as HTMLInputElement).disabled).toBe(false);
  });

  it("uploads through the API client for the selected project", async () => {
    listProjects.mockResolvedValue([ALPHA]);
    uploadDocument.mockResolvedValue(UPLOADED);
    render(<ProjectsPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Alpha API/ }));
    expect(screen.getByText("Alpha API", { selector: "strong" })).toBeTruthy();

    const file = new File(['{"openapi":"3.0.0"}'], "spec.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("dropzone-input"), { target: { files: [file] } });
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(uploadDocument).toHaveBeenCalledTimes(1));
    expect(uploadDocument.mock.calls[0]?.[0]).toBe(file);
    expect(uploadDocument.mock.calls[0]?.[1]).toBe("id-alpha"); // the selected project's id
    expect(await screen.findByText(/is processed and ready to search/)).toBeTruthy();
  });
});
