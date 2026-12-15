/**
 * Client-side upload checks. UX only: the backend validator
 * (`backend/app/ingestion/validator.py`) is authoritative and also inspects content.
 * A matching extension says nothing about whether a file is a valid OpenAPI spec.
 */

/** Mirrors `ALLOWED_EXTENSIONS` in the backend validator. */
export const ALLOWED_EXTENSIONS: readonly string[] = [".json", ".yaml", ".yml", ".pdf", ".md", ".txt"];

/** Mirrors `MAX_UPLOAD_BYTES` / `max_upload_size_mb` (20 MB, the backend's hard ceiling). */
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Final suffix only, lowercase ("a.json.exe" -> ".exe"), like the backend. */
export function getExtension(filename: string): string {
  const dot = filename.lastIndexOf(".");
  // A leading dot (".json") is a dotfile with no suffix, as in Python's PurePosixPath.
  return dot <= 0 || dot === filename.length - 1 ? "" : filename.slice(dot).toLowerCase();
}

/** Returns a user-facing error message, or `null` if the file passes the client checks. */
export function validateFile(file: File, maxBytes: number = MAX_UPLOAD_BYTES): string | null {
  const extension = getExtension(file.name);
  if (!extension) return "File must have an extension.";
  if (!ALLOWED_EXTENSIONS.includes(extension)) {
    return `Unsupported file type "${extension}". Allowed: ${ALLOWED_EXTENSIONS.join(", ")}.`;
  }
  if (file.size === 0) return "File is empty.";
  if (file.size > maxBytes) {
    return `File is ${formatBytes(file.size)}; the limit is ${formatBytes(maxBytes)}.`;
  }
  return null;
}
