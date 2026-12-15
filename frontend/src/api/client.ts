/**
 * Typed HTTP client over the native Fetch API (TASK-602).
 *
 * Backend contract (read from `backend/app`):
 * - Business routes live under `/api/v1`; probes (`/health`, `/ready`) are at the root.
 * - Errors are JSON `{ error, code, correlation_id }`; validation failures (422) add `details`.
 * - There is no authentication layer yet, so no auth headers are sent.
 */

/** Backend error body (`_error_body` in `backend/app/main.py`). */
export interface BackendErrorBody {
  error: string;
  code: string;
  correlation_id?: string | null;
  details?: unknown;
}

export type ApiErrorKind =
  | "http" // non-2xx response
  | "network" // fetch itself failed (offline, DNS, CORS, reset)
  | "aborted" // the caller's AbortSignal fired
  | "parse"; // a 2xx body that is not the JSON we expected

export interface ApiErrorInit {
  kind: ApiErrorKind;
  message: string;
  status?: number;
  code?: string;
  correlationId?: string;
  details?: unknown;
  cause?: unknown;
}

/** Every failure of this client. Narrow on `kind`; `status`/`code` are set for `http`. */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | undefined;
  readonly code: string | undefined;
  readonly correlationId: string | undefined;
  readonly details: unknown;
  /** The underlying failure (set manually: the ES2020 lib has no `Error.cause`). */
  readonly cause: unknown;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.cause = init.cause;
    this.name = "ApiError";
    this.kind = init.kind;
    this.status = init.status;
    this.code = init.code;
    this.correlationId = init.correlationId;
    this.details = init.details;
  }

  /** True for failures that may succeed if the identical request is sent again. */
  get retryable(): boolean {
    if (this.kind === "network") return true;
    return this.kind === "http" && this.status !== undefined && RETRYABLE_STATUSES.has(this.status);
  }
}

const RETRYABLE_STATUSES: ReadonlySet<number> = new Set([408, 429, 500, 502, 503, 504]);

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export type QueryParams = Record<string, string | number | boolean | null | undefined>;

export interface RequestOptions {
  /** Plain values are sent as JSON; `FormData` is sent as multipart (boundary set by fetch). */
  body?: unknown;
  query?: QueryParams;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** Injectable for tests; defaults to the global `fetch`. */
  fetchImpl?: typeof fetch;
}

/**
 * Backend base URL from `VITE_API_BASE_URL`. Empty (the default) means same origin: the Vite
 * dev server proxies `/api` to the backend and the production nginx does the same.
 */
export function getApiBaseUrl(): string {
  const raw: unknown = import.meta.env.VITE_API_BASE_URL;
  return typeof raw === "string" ? raw.trim().replace(/\/+$/, "") : "";
}

export function buildUrl(path: string, query?: QueryParams, baseUrl: string = getApiBaseUrl()): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  let url = `${baseUrl}${normalized}`;
  if (query) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== null && value !== undefined) params.append(key, String(value));
    }
    const qs = params.toString();
    if (qs) url += `${url.includes("?") ? "&" : "?"}${qs}`;
  }
  return url;
}

/** Wrap a thrown `fetch` failure: an abort is `aborted`, anything else is `network`. */
export function toTransportError(error: unknown, signal?: AbortSignal): ApiError {
  if (signal?.aborted || (error instanceof DOMException && error.name === "AbortError")) {
    return new ApiError({ kind: "aborted", message: "Request was cancelled.", cause: error });
  }
  return new ApiError({
    kind: "network",
    message: "Could not reach the server. Check your connection and try again.",
    cause: error,
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Build an `http` ApiError from a non-2xx response, using the backend error body if present. */
export async function toHttpError(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    const text = await response.text();
    body = text ? (JSON.parse(text) as unknown) : undefined;
  } catch {
    body = undefined; // not JSON (e.g. a proxy's HTML error page): fall back to status text
  }
  const fallback = response.statusText || `Request failed with status ${response.status}`;
  if (isRecord(body)) {
    return new ApiError({
      kind: "http",
      status: response.status,
      message: typeof body.error === "string" ? body.error : fallback,
      code: typeof body.code === "string" ? body.code : undefined,
      correlationId: typeof body.correlation_id === "string" ? body.correlation_id : undefined,
      details: body.details,
    });
  }
  return new ApiError({ kind: "http", status: response.status, message: fallback });
}

/** Send a request and parse the JSON response. Empty bodies (204, no content) give `undefined`. */
export async function request<T>(
  method: HttpMethod,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const { body, query, headers, signal, fetchImpl = fetch } = options;
  const init: RequestInit = {
    method,
    headers: { Accept: "application/json", ...headers },
    signal: signal ?? null,
  };
  if (body !== undefined) {
    if (body instanceof FormData) {
      init.body = body; // never set Content-Type here: fetch adds the multipart boundary
    } else {
      init.body = JSON.stringify(body);
      init.headers = { ...init.headers, "Content-Type": "application/json" };
    }
  }

  let response: Response;
  try {
    response = await fetchImpl(buildUrl(path, query), init);
  } catch (error) {
    throw toTransportError(error, signal);
  }

  if (!response.ok) throw await toHttpError(response);

  let text: string;
  try {
    text = await response.text();
  } catch (error) {
    throw toTransportError(error, signal);
  }
  if (!text) return undefined as T; // 204 / empty body: callers type this as void
  try {
    return JSON.parse(text) as T;
  } catch (error) {
    throw new ApiError({
      kind: "parse",
      status: response.status,
      message: "The server returned a response that is not valid JSON.",
      cause: error,
    });
  }
}

type BodylessOptions = Omit<RequestOptions, "body">;

export const api = {
  get: <T>(path: string, options?: BodylessOptions) => request<T>("GET", path, options),
  post: <T>(path: string, body?: unknown, options?: BodylessOptions) =>
    request<T>("POST", path, { ...options, body }),
  put: <T>(path: string, body?: unknown, options?: BodylessOptions) =>
    request<T>("PUT", path, { ...options, body }),
  patch: <T>(path: string, body?: unknown, options?: BodylessOptions) =>
    request<T>("PATCH", path, { ...options, body }),
  delete: <T>(path: string, options?: BodylessOptions) => request<T>("DELETE", path, options),
};

// --- Typed endpoints that exist in the backend today -----------------------------------------

/** Ingestion lifecycle of a document (`DocumentStatus` in the backend). */
export type DocumentStatus = "PENDING" | "PARSING" | "INDEXING" | "READY" | "FAILED";

/** `DocumentResponse` (`backend/app/schemas/document.py`): returned by upload and status routes. */
export interface DocumentResponse {
  id: string;
  project_id: string;
  filename: string;
  file_type: "openapi_json" | "openapi_yaml" | "pdf" | "markdown" | "text";
  status: DocumentStatus;
  /** Safe failure reason; set only when `status` is `FAILED`. */
  error_message: string | null;
  created_at: string;
  updated_at: string;
  /** Set once ingestion finished (`READY` or `FAILED`). */
  completed_at: string | null;
}

/** @deprecated Kept as an alias; the upload now returns a full `DocumentResponse`. */
export type DocumentUploadResponse = DocumentResponse;

export interface HealthResponse {
  status: string;
}

/** `GET /health` (liveness; root path, not versioned). */
export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return api.get<HealthResponse>("/health", signal ? { signal } : undefined);
}

/**
 * `POST /api/v1/documents/upload` (multipart fields `file` and `project_id`; responds 201 with the
 * document in status `PENDING`; ingestion continues on the server, see {@link getDocument}).
 */
export function uploadDocument(
  file: File,
  projectId: string,
  signal?: AbortSignal,
): Promise<DocumentResponse> {
  const form = new FormData();
  form.append("file", file);
  form.append("project_id", projectId);
  return api.post<DocumentResponse>("/api/v1/documents/upload", form, signal ? { signal } : undefined);
}

/** `GET /api/v1/documents/{id}`: the document's current ingestion status. */
export function getDocument(documentId: string, signal?: AbortSignal): Promise<DocumentResponse> {
  return api.get<DocumentResponse>(
    `/api/v1/documents/${encodeURIComponent(documentId)}`,
    signal ? { signal } : undefined,
  );
}
