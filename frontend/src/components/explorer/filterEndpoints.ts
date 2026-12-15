import type { EndpointSummary } from "../../types/endpoint";

export interface EndpointFilters {
  query: string;
  methods: ReadonlySet<string>;
  tags: ReadonlySet<string>;
}

/**
 * Filters compose with AND across kinds: every whitespace-separated search term must appear in the
 * method, path, summary or operation id; the method must be one of the selected methods (when any
 * are selected); and the endpoint must carry at least one selected tag (when any are selected).
 */
export function filterEndpoints(endpoints: readonly EndpointSummary[], filters: EndpointFilters): EndpointSummary[] {
  const terms = filters.query.toLowerCase().split(/\s+/).filter(Boolean);
  return endpoints.filter((endpoint) => {
    if (filters.methods.size > 0 && !filters.methods.has(endpoint.method)) return false;
    if (filters.tags.size > 0 && !endpoint.tags.some((tag) => filters.tags.has(tag))) return false;
    if (terms.length === 0) return true;
    const haystack = [endpoint.method, endpoint.path, endpoint.summary, endpoint.operation_id]
      .filter((part): part is string => Boolean(part))
      .join(" ")
      .toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

/** Distinct tags present in the data, sorted. */
export function collectTags(endpoints: readonly EndpointSummary[]): string[] {
  return [...new Set(endpoints.flatMap((endpoint) => endpoint.tags))].sort((a, b) => a.localeCompare(b));
}
