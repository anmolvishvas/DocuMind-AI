/**
 * Project types. They mirror `ProjectResponse` / `ProjectCreate` in
 * `backend/app/schemas/project.py` (`GET|POST /api/v1/projects`).
 */
export interface Project {
  id: string;
  name: string;
  description?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface ProjectCreateRequest {
  name: string;
}
