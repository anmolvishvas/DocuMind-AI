/** Endpoint catalog (`backend/app/api/v1/explorer.py`). */
import { ApiError, api } from "./client";
import type { EndpointDetails, EndpointListResponse, EndpointSummary } from "../types/endpoint";

const PAGE_SIZE = 200; // MAX_ENDPOINT_PAGE_SIZE in the backend
const MAX_PAGES = 50; // safety stop: 10,000 endpoints

const base = (projectId: string) => `/api/v1/projects/${encodeURIComponent(projectId)}/endpoints`;

/** Every endpoint of a project, following the backend's pagination. */
export async function listAllEndpoints(projectId: string, signal?: AbortSignal): Promise<EndpointSummary[]> {
  const all: EndpointSummary[] = [];
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const result = await api.get<EndpointListResponse>(base(projectId), {
      query: { limit: PAGE_SIZE, offset: page * PAGE_SIZE },
      ...(signal ? { signal } : {}),
    });
    if (!result || !Array.isArray(result.endpoints)) {
      throw new ApiError({ kind: "parse", message: "The endpoints response was not a list." });
    }
    all.push(...result.endpoints);
    if (!result.has_more || result.endpoints.length === 0) break;
  }
  return all;
}

/** The full documented contract of one endpoint. */
export function getEndpointDetails(
  projectId: string,
  endpointId: string,
  signal?: AbortSignal,
): Promise<EndpointDetails> {
  return api.get<EndpointDetails>(`${base(projectId)}/${encodeURIComponent(endpointId)}`, signal ? { signal } : undefined);
}
