// GET green, POST blue, PUT orange, PATCH purple, DELETE red.
const STYLES: Record<string, string> = {
  GET: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  POST: "bg-blue-500/15 text-blue-300 border-blue-500/30",
  PUT: "bg-orange-500/15 text-orange-300 border-orange-500/30",
  PATCH: "bg-purple-500/15 text-purple-300 border-purple-500/30",
  DELETE: "bg-red-500/15 text-red-300 border-red-500/30",
};

/** Active-state classes for the method filter chips (same palette as the badge). */
export const METHOD_ACTIVE: Record<string, string> = {
  GET: "border-emerald-500/50 bg-emerald-500/20 text-emerald-300",
  POST: "border-blue-500/50 bg-blue-500/20 text-blue-300",
  PUT: "border-orange-500/50 bg-orange-500/20 text-orange-300",
  PATCH: "border-purple-500/50 bg-purple-500/20 text-purple-300",
  DELETE: "border-red-500/50 bg-red-500/20 text-red-300",
};

export function MethodBadge({ method }: { method: string }) {
  return (
    <span
      className={`inline-block w-[3.75rem] shrink-0 rounded-md border px-1.5 py-0.5 text-center font-mono text-[11px] font-semibold tracking-wide ${
        STYLES[method] ?? "bg-zinc-500/15 text-zinc-300 border-zinc-500/30"
      }`}
    >
      {method}
    </span>
  );
}
