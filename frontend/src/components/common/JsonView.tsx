import type { ReactNode } from "react";

// string (optionally a key when followed by ":") | number | literal
const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|\b(true|false|null)\b/g;

/** Colour JSON text without injecting HTML: returns React nodes only. */
export function highlightJson(json: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let n = 0;
  for (const m of json.matchAll(TOKEN)) {
    const index = m.index ?? 0;
    if (index > last) out.push(json.slice(last, index));
    const [whole, str, colon, num, lit] = m;
    if (str !== undefined) {
      out.push(
        <span key={n++} className={colon ? "text-indigo-300" : "text-emerald-300"}>
          {str}
        </span>,
      );
      if (colon) out.push(colon);
    } else if (num !== undefined) {
      out.push(<span key={n++} className="text-sky-300">{num}</span>);
    } else if (lit !== undefined) {
      out.push(<span key={n++} className="text-amber-300">{lit}</span>);
    }
    last = index + whole.length;
  }
  if (last < json.length) out.push(json.slice(last));
  return out;
}

/** Read-only, syntax-highlighted JSON block that scrolls inside its own box. */
export function JsonView({ value, className }: { value: unknown; className?: string }) {
  const text = JSON.stringify(value, null, 2) ?? "";
  return (
    <pre className={className ?? "max-h-[28rem] overflow-auto p-3 text-[13px] leading-relaxed text-zinc-300"}>
      <code className="font-mono" data-language="json">{highlightJson(text)}</code>
    </pre>
  );
}
