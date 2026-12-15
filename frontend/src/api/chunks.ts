/**
 * Source chunk lookup for the citation drawer (TASK-605).
 *
 * The backend's `Citation` has `chunk_id` but no chunk text, and no route returns a chunk.
 * This calls the proposed read-only `GET /api/v1/projects/{project_id}/chunks/{chunk_id}`
 * (reads `document_chunks.content` by id, scoped to the project). Until it exists the call fails
 * (404) and the drawer says so instead of showing anything made up.
 */
import { ApiError, api } from "./client";
import type { ChunkSource } from "../types/chat";

export async function getChunk(projectId: string, chunkId: string, signal?: AbortSignal): Promise<ChunkSource> {
  const path = `/api/v1/projects/${encodeURIComponent(projectId)}/chunks/${encodeURIComponent(chunkId)}`;
  const result = await api.get<unknown>(path, signal ? { signal } : undefined);
  if (
    typeof result !== "object" || result === null ||
    typeof (result as ChunkSource).content !== "string" ||
    (result as ChunkSource).chunk_id !== chunkId
  ) {
    throw new ApiError({ kind: "parse", message: "The chunk response was not valid." });
  }
  return result as ChunkSource;
}
