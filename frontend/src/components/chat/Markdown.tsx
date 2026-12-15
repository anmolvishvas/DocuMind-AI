import type { ReactNode } from "react";

import { CodeBlock, CodeGroup } from "./CodeBlock";
import { groupCodeVariants, parseMarkdown, type InlineNode } from "./parseMarkdown";

function Inline({ nodes }: { nodes: InlineNode[] }): ReactNode {
  return nodes.map((n, i) => {
    switch (n.t) {
      case "text":
        return n.v;
      case "code":
        return <code key={i} className="rounded-md border border-border bg-zinc-800/70 px-1.5 py-0.5 font-mono text-[0.85em] text-indigo-200">{n.v}</code>;
      case "strong":
        return <strong key={i}><Inline nodes={n.c} /></strong>;
      case "em":
        return <em key={i}><Inline nodes={n.c} /></em>;
      case "link":
        return <a key={i} href={n.href} target="_blank" rel="noreferrer noopener" className="text-brand-glow underline"><Inline nodes={n.c} /></a>;
    }
  });
}

const HEADING_CLASS = {
  1: "pt-1 text-xl font-semibold tracking-tight", 2: "pt-1 text-lg font-semibold tracking-tight", 3: "pt-0.5 text-base font-semibold",
  4: "text-sm font-semibold", 5: "text-sm font-semibold", 6: "text-sm font-medium text-muted",
} as const;

/** Renders assistant Markdown as React elements (no raw HTML is ever injected). */
export function Markdown({ source }: { source: string }) {
  const items = groupCodeVariants(parseMarkdown(source));
  return (
    <div className="space-y-3.5 break-words text-sm leading-7 text-zinc-200">
      {items.map((item, i) => {
        if (item.kind === "codegroup") return <CodeGroup key={i} blocks={item.blocks} />;
        if (item.kind === "code") return <CodeBlock key={i} code={item.block.code} lang={item.block.lang} />;
        const b = item.block;
        switch (b.t) {
          case "heading": {
            const Tag = `h${b.level}` as const;
            return <Tag key={i} className={HEADING_CLASS[b.level]}><Inline nodes={b.c} /></Tag>;
          }
          case "paragraph":
            return <p key={i} className="whitespace-pre-line"><Inline nodes={b.c} /></p>;
          case "quote":
            return <blockquote key={i} className="whitespace-pre-line rounded-r-lg border-l-2 border-brand/60 bg-brand/5 py-1 pl-3 text-muted"><Inline nodes={b.c} /></blockquote>;
          case "table":
            return (
              <div key={i} className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full border-collapse text-left text-[13px]">
                  <thead className="bg-zinc-800/60 text-xs uppercase tracking-wide text-muted">
                    <tr>
                      {b.head.map((cell, c) => (
                        <th key={c} scope="col" style={{ textAlign: b.align[c] }} className="whitespace-nowrap px-3 py-2 font-medium">
                          <Inline nodes={cell} />
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {b.rows.map((row, r) => (
                      <tr key={r} className="leading-normal hover:bg-zinc-800/30">
                        {row.map((cell, c) => (
                          <td key={c} style={{ textAlign: b.align[c] }} className="px-3 py-2 align-top">
                            <Inline nodes={cell} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case "list": {
            const List = b.ordered ? "ol" : "ul";
            return (
              <List key={i} className={`${b.ordered ? "list-decimal" : "list-disc"} space-y-1.5 pl-5 marker:text-zinc-500`}>
                {b.items.map((it, j) => <li key={j}><Inline nodes={it} /></li>)}
              </List>
            );
          }
        }
      })}
    </div>
  );
}
