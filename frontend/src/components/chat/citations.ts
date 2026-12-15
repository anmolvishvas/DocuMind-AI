import type { Citation } from "../../types/chat";

/** `[Doc: file | Route: GET /x]` markers the grounded prompt asks the model to write. */
const MARKER = /\[\s*Doc:\s*[^[\]|]+?\s*(?:\|\s*Route:\s*[^[\]|]*?\s*)?\]/gi;
/** An incomplete marker at the very end of a still-streaming answer. */
const PARTIAL_MARKER = /\[\s*(?:Doc:[^\]]*|D|Do|Doc)?$/i;

/** Remove citation markers (chips show them instead); hide a half-streamed one when `streaming`. */
export function stripCitationMarkers(text: string, streaming = false): string {
  let out = text.replace(MARKER, "").replace(/[ \t]+$/gm, "");
  if (streaming) out = out.replace(PARTIAL_MARKER, "").replace(/[ \t]+$/, "");
  return out;
}

/** One citation per chunk, first occurrence wins, order preserved. */
export function uniqueCitations(citations: readonly Citation[]): Citation[] {
  const seen = new Set<string>();
  return citations.filter((c) => !seen.has(c.chunk_id) && seen.add(c.chunk_id));
}

export function citationLabel(c: Citation): string {
  if (c.route_path) return c.http_method ? `${c.http_method} ${c.route_path}` : c.route_path;
  return c.document_filename;
}
