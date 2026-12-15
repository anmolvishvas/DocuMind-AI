// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import * as endpointsApi from "../api/endpoints";
import * as projectsApi from "../api/projects";
import type { EndpointDetails, EndpointSummary } from "../types/endpoint";
import ExplorerPage from "./ExplorerPage";

vi.mock("../api/projects", () => ({ listProjects: vi.fn(), createProject: vi.fn() }));
vi.mock("../api/endpoints", () => ({ listAllEndpoints: vi.fn(), getEndpointDetails: vi.fn() }));

const listProjects = vi.mocked(projectsApi.listProjects);
const listAllEndpoints = vi.mocked(endpointsApi.listAllEndpoints);
const getEndpointDetails = vi.mocked(endpointsApi.getEndpointDetails);

const DOC = { document_id: "d1", filename: "spec.json" };
const summary = (over: Partial<EndpointSummary>): EndpointSummary => ({
  endpoint_id: "e",
  method: "GET",
  path: "/x",
  summary: null,
  description: null,
  operation_id: null,
  tags: [],
  document: DOC,
  ...over,
});
const LIST_PETS = summary({ endpoint_id: "e1", path: "/pets", summary: "List pets", tags: ["pets"] });
const ADD_PET = summary({ endpoint_id: "e2", method: "POST", path: "/pets", summary: "Create a pet", tags: ["pets"] });
const GET_USER = summary({ endpoint_id: "e3", path: "/users/{id}", tags: ["users"] });

const details = (s: EndpointSummary): EndpointDetails => ({
  ...s,
  project_id: "p1",
  parameters: [],
  request_body: null,
  responses: [
    {
      status_code: "200",
      description: "OK",
      content: [{ media_type: "application/json", schema_definition: { type: "object", properties: { petName: { type: "string" } } } }],
    },
  ],
  security: [],
  recursive_schemas: {},
});

beforeEach(() => {
  listProjects.mockReset().mockResolvedValue([{ id: "p1", name: "Pets API" }]);
  listAllEndpoints.mockReset().mockResolvedValue([LIST_PETS, ADD_PET, GET_USER]);
  getEndpointDetails.mockReset().mockImplementation(async (_p, id) => details([LIST_PETS, ADD_PET, GET_USER].find((e) => e.endpoint_id === id)!));
});
afterEach(cleanup);

const list = () => screen.getByRole("list", { name: "Endpoints" });

describe("ExplorerPage", () => {
  it("shows a loading state then the endpoints", async () => {
    render(<ExplorerPage />);
    expect(screen.getByRole("status", { name: "Loading projects" })).toBeTruthy();
    await screen.findByText("List pets");
    expect(listAllEndpoints).toHaveBeenCalledWith("p1", expect.any(AbortSignal));
    expect(within(list()).getAllByRole("button")).toHaveLength(3);
  });

  it("shows an error with retry when endpoints fail to load", async () => {
    listAllEndpoints.mockRejectedValueOnce(new ApiError({ kind: "http", status: 500, message: "boom" }));
    render(<ExplorerPage />);
    expect((await screen.findByRole("alert")).textContent).toContain("Could not load endpoints: boom");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("List pets");
  });

  it("shows an empty state when the project has no endpoints", async () => {
    listAllEndpoints.mockResolvedValue([]);
    render(<ExplorerPage />);
    expect(await screen.findByText("No endpoints yet")).toBeTruthy();
  });

  it("filters by search text, method and tag, with a no-match empty state", async () => {
    render(<ExplorerPage />);
    await screen.findByText("List pets");

    await userEvent.type(screen.getByLabelText("Search endpoints"), "users");
    expect(within(list()).getAllByRole("button")).toHaveLength(1);

    await userEvent.clear(screen.getByLabelText("Search endpoints"));
    await userEvent.click(within(screen.getByRole("group", { name: "Filter by method" })).getByRole("button", { name: "POST" }));
    expect(within(list()).getAllByRole("button")).toHaveLength(1);
    expect(screen.getByText("Create a pet")).toBeTruthy();

    await userEvent.click(within(screen.getByRole("group", { name: "Filter by tag" })).getByRole("button", { name: "users" }));
    expect(screen.getByText("No endpoints match your filters")).toBeTruthy();

    await userEvent.click(screen.getAllByRole("button", { name: "Clear filters" })[0]!);
    expect(within(list()).getAllByRole("button")).toHaveLength(3);
  });

  it("selects an endpoint, highlights it and shows its schemas", async () => {
    render(<ExplorerPage />);
    await screen.findByText("List pets");
    expect(screen.getByText(/Select an endpoint/)).toBeTruthy();

    const row = screen.getByText("List pets").closest("button")!;
    await userEvent.click(row);
    await waitFor(() => expect(screen.getByText("petName")).toBeTruthy());
    expect(row.getAttribute("aria-current")).toBe("true");
    await userEvent.click(screen.getByRole("tab", { name: /^Request/ }));
    expect(screen.getByText("This endpoint declares no request body.")).toBeTruthy();

    await userEvent.click(screen.getByText("Create a pet").closest("button")!);
    await waitFor(() => expect(getEndpointDetails).toHaveBeenCalledWith("p1", "e2", expect.any(AbortSignal)));
    expect(row.getAttribute("aria-current")).toBeNull();
  });
});
