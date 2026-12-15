import { Bot, Check, Copy, FileText, User } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "../../lib/utils";
import type { ChatMessage, Citation } from "../../types/chat";
import { Button } from "../ui/button";
import { citationLabel, stripCitationMarkers } from "./citations";
import { copyText } from "./clipboard";
import { Markdown } from "./Markdown";

export interface MessageBubbleProps {
  message: ChatMessage;
  /** Chunk currently open in the drawer, to mark its chip. */
  selectedChunkId?: string | null;
  onSelectCitation?: (message: ChatMessage, citation: Citation) => void;
}

function CopyAnswer({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label="Copy response"
      onClick={() => {
        void copyText(text).then((ok) => {
          if (!ok) return;
          setCopied(true);
          window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
    </Button>
  );
}

/** Renders one chat turn. Presentation only: no network, no state beyond copy feedback. */
export function MessageBubble({ message, selectedChunkId = null, onSelectCitation }: MessageBubbleProps) {
  const isUser = message.role === "user";
  const streaming = message.status === "streaming";
  const text = isUser ? message.content : stripCitationMarkers(message.content, streaming);
  const empty = text.trim() === "";

  return (
    <article
      aria-label={isUser ? "Your message" : "Assistant message"}
      data-role={message.role}
      className={cn("flex gap-3", isUser && "flex-row-reverse")}
    >
      <div
        aria-hidden="true"
        className={cn("mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full", isUser ? "bg-zinc-700 text-zinc-100" : "bg-brand/20 text-indigo-300 ring-1 ring-inset ring-brand/30")}
      >
        {isUser ? <User className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
      </div>
      <div className={cn("min-w-0 space-y-3", isUser ? "max-w-[85%] rounded-2xl rounded-tr-md border border-brand/30 bg-brand/15 px-4 py-2.5 sm:max-w-[75%]" : "max-w-full flex-1 pt-0.5")}>
        {isUser ? (
          <p className="whitespace-pre-wrap break-words text-sm">{message.content}</p>
        ) : empty && streaming ? (
          <p role="status" className="flex items-center gap-2 text-sm text-muted">
            <span aria-hidden="true" className="flex gap-1">
              {[0, 150, 300].map((d) => (
                <span key={d} style={{ animationDelay: `${d}ms` }} className="h-1.5 w-1.5 rounded-full bg-indigo-300 motion-safe:animate-bounce" />
              ))}
            </span>
            Thinking…
          </p>
        ) : empty && message.status === "done" ? (
          <p className="text-sm text-muted">The assistant returned an empty answer.</p>
        ) : (
          <Markdown source={text} />
        )}

        {!isUser && message.status === "stopped" && <p className="text-xs text-muted">Generation stopped.</p>}
        {!isUser && message.status === "error" && (
          <p role="alert" className="rounded-md border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-xs text-rose-300">
            {message.error ?? "Something went wrong."}
          </p>
        )}

        {!isUser && message.citations.length > 0 && (
          <div role="group" aria-label="Sources" className="flex flex-wrap items-center gap-1.5 border-t border-border/70 pt-3">
            <span className="mr-1 text-[11px] font-medium uppercase tracking-wide text-muted">Sources</span>
            {message.citations.map((c) => {
              const selected = c.chunk_id === selectedChunkId;
              return (
                <button
                  key={c.chunk_id}
                  type="button"
                  aria-pressed={selected}
                  aria-label={`Source: ${c.document_filename}${c.route_path ? ` ${citationLabel(c)}` : ""}`}
                  title={c.document_filename}
                  onClick={() => onSelectCitation?.(message, c)}
                  className={cn(
                    "inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-glow",
                    selected ? "border-brand bg-brand/25 text-indigo-100" : "border-border bg-zinc-800/50 text-zinc-300 hover:border-brand/50 hover:bg-brand/10 hover:text-indigo-100",
                  )}
                >
                  <FileText aria-hidden="true" className="h-3 w-3 shrink-0 text-indigo-300" />
                  {c.http_method && c.route_path && <span className="font-mono font-semibold text-indigo-300">{c.http_method}</span>}
                  <span className="truncate font-mono">{c.route_path ?? c.document_filename}</span>
                </button>
              );
            })}
          </div>
        )}

        {!isUser && !streaming && !empty && (
          <div className="-mt-1 flex"><CopyAnswer text={text} /></div>
        )}
      </div>
    </article>
  );
}
