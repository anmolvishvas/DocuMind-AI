/**
 * Endpoint catalog types. They mirror `EndpointSummary`, `ListApiEndpointsResult` and
 * `EndpointDetails` in `backend/app/schemas/mcp.py`
 * (`GET /api/v1/projects/{id}/endpoints[/{endpoint_id}]`, `backend/app/api/v1/explorer.py`).
 */

export type EndpointMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "OPTIONS" | "HEAD" | "TRACE";

/** A JSON Schema as stored by the backend: a mapping, a boolean (OpenAPI 3.1) or absent. */
export type SchemaDefinition = Record<string, unknown> | boolean;

export interface DocumentRef {
  document_id: string;
  filename: string | null;
}

export interface EndpointSummary {
  endpoint_id: string;
  method: EndpointMethod;
  path: string;
  summary: string | null;
  description: string | null;
  operation_id: string | null;
  tags: string[];
  document: DocumentRef;
}

export interface EndpointListResponse {
  project_id: string;
  total: number;
  count: number;
  limit: number;
  offset: number;
  has_more: boolean;
  endpoints: EndpointSummary[];
}

export interface EndpointParameter {
  name: string;
  location: "path" | "query" | "header" | "cookie";
  required: boolean;
  description: string | null;
  schema_definition: SchemaDefinition | null;
}

export interface ContentSchema {
  media_type: string;
  schema_definition: SchemaDefinition | null;
}

export interface EndpointRequestBody {
  description: string | null;
  required: boolean;
  content: ContentSchema[];
}

export interface EndpointResponseDoc {
  /** A status code, a range ("2XX") or "default". */
  status_code: string;
  description: string | null;
  content: ContentSchema[];
}

export interface EndpointDetails {
  endpoint_id: string;
  project_id: string;
  method: EndpointMethod;
  path: string;
  summary: string | null;
  description: string | null;
  operation_id: string | null;
  tags: string[];
  parameters: EndpointParameter[];
  request_body: EndpointRequestBody | null;
  responses: EndpointResponseDoc[];
  security: Record<string, unknown>[];
  /** Targets of the `$ref` pointers left in the schemas because of recursion, keyed by pointer. */
  recursive_schemas: Record<string, unknown>;
  document: DocumentRef;
}
