import { Check, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "../../lib/utils";
import { Button } from "../ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../ui/tabs";
import { highlightJson } from "../common/JsonView";
import { copyText } from "./clipboard";

export interface CodeBlockProps {
  code: string;
  /** Fence language; empty when the model gave none. */
  lang: string;
  /** Hide the header label (the surrounding tab already names the language). */
  showLabel?: boolean;
}

/** A fenced code block: language label, copy button with feedback, scrollable, whitespace kept. */
export function CodeBlock({ code, lang, showLabel = true }: CodeBlockProps) {
  const [copied, setCopied] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async (): Promise<void> => {
    setCopied((await copyText(code)) ? "copied" : "failed");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied("idle"), 1500);
  };

  return (
    <figure className="overflow-hidden rounded-lg border border-border bg-zinc-950 text-left leading-normal">
      <figcaption className="flex items-center justify-between gap-2 border-b border-border bg-zinc-900/70 px-3 py-1">
        <span className={cn("font-mono text-xs text-muted", !showLabel && "sr-only")}>{lang || "text"}</span>
        <Button variant="ghost" size="sm" aria-label="Copy code" onClick={() => void copy()} className="ml-auto h-7 px-2">
          {copied === "copied" ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
          <span aria-live="polite">{copied === "copied" ? "Copied" : copied === "failed" ? "Copy failed" : "Copy"}</span>
        </Button>
      </figcaption>
      <pre className="max-h-[24rem] overflow-auto p-3.5 text-[13px] leading-relaxed">
        <code className="font-mono text-zinc-200" data-language={lang || undefined}>{lang === "json" ? highlightJson(code) : code}</code>
      </pre>
    </figure>
  );
}

/** Tabs over genuinely distinct language variants (never synthesised). */
export function CodeGroup({ blocks }: { blocks: ReadonlyArray<{ lang: string; code: string }> }) {
  return (
    <Tabs defaultValue={blocks[0]?.lang} className="space-y-2">
      <TabsList className="h-8 max-w-full overflow-x-auto" aria-label="Code language">
        {blocks.map((b) => (
          <TabsTrigger key={b.lang} value={b.lang} className="font-mono text-xs">{b.lang}</TabsTrigger>
        ))}
      </TabsList>
      {blocks.map((b) => (
        <TabsContent key={b.lang} value={b.lang} className="mt-0">
          <CodeBlock code={b.code} lang={b.lang} showLabel={false} />
        </TabsContent>
      ))}
    </Tabs>
  );
}
