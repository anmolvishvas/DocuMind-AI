/** Project endpoints (`backend/app/api/v1/projects.py`). The backend returns a bare JSON array. */
import { ApiError, api } from "./client";
import type { Project, ProjectCreateRequest } from "../types/project";

const PROJECTS_PATH = "/api/v1/projects";

/** `GET /api/v1/projects` (expected: a JSON array of projects). */
export async function listProjects(signal?: AbortSignal): Promise<Project[]> {
  const result = await api.get<unknown>(PROJECTS_PATH, signal ? { signal } : undefined);
  if (!Array.isArray(result)) {
    throw new ApiError({ kind: "parse", message: "The projects response was not a list." });
  }
  return result as Project[];
}

/** `POST /api/v1/projects` with `{ name }` (expected: the created project). */
export function createProject(name: string, signal?: AbortSignal): Promise<Project> {
  const body: ProjectCreateRequest = { name };
  return api.post<Project>(PROJECTS_PATH, body, signal ? { signal } : undefined);
}
