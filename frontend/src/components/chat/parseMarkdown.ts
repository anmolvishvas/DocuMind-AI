/** Minimal, dependency-free Markdown parser for assistant answers. Pure; no HTML is produced. */

export type InlineNode =
  | { t: "text"; v: string }
  | { t: "code"; v: string }
  | { t: "strong"; c: InlineNode[] }
  | { t: "em"; c: InlineNode[] }
  | { t: "link"; href: string; c: InlineNode[] };

export type Block =
  | { t: "heading"; level: 1 | 2 | 3 | 4 | 5 | 6; c: InlineNode[] }
  | { t: "paragraph"; c: InlineNode[] }
  | { t: "list"; ordered: boolean; items: InlineNode[][] }
  | { t: "quote"; c: InlineNode[] }
  | { t: "table"; head: InlineNode[][]; align: Array<"left" | "center" | "right">; rows: InlineNode[][][] }
  | { t: "code"; lang: string; code: string };

// code | bold | italic | link (http/https/mailto only)
const INLINE = /`([^`\n]+)`|\*\*(.+?)\*\*|\*([^*\s][^*\n]*?)\*|\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s)]+)\)/g;

export function parseInline(src: string): InlineNode[] {
  const out: InlineNode[] = [];
  let last = 0;
  for (const m of src.matchAll(INLINE)) {
    const index = m.index ?? 0;
    if (index > last) out.push({ t: "text", v: src.slice(last, index) });
    if (m[1] !== undefined) out.push({ t: "code", v: m[1] });
    else if (m[2] !== undefined) out.push({ t: "strong", c: parseInline(m[2]) });
    else if (m[3] !== undefined) out.push({ t: "em", c: parseInline(m[3]) });
    else if (m[4] !== undefined && m[5] !== undefined) out.push({ t: "link", href: m[5], c: parseInline(m[4]) });
    last = index + m[0].length;
  }
  if (last < src.length) out.push({ t: "text", v: src.slice(last) });
  return out;
}

const FENCE_OPEN = /^\s{0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const BULLET = /^\s*[-*+]\s+(.*)$/;
const ORDERED = /^\s*\d+[.)]\s+(.*)$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;

const TABLE_ROW = /^\s*\|.*\|\s*$/;
const TABLE_RULE = /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/;

function splitRow(line: string): string[] {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

const startsBlock = (line: string): boolean =>
  TABLE_ROW.test(line) || FENCE_OPEN.test(line) || HEADING.test(line) || BULLET.test(line) || ORDERED.test(line) || QUOTE.test(line);

/**
 * Parse Markdown into blocks. An unterminated fence (a still-streaming answer) is treated as a
 * code block running to the end of the text so partial code renders as code.
 */
export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (line.trim() === "") {
      i++;
      continue;
    }
    const fence = FENCE_OPEN.exec(line);
    if (fence) {
      const marker = fence[1] ?? "```";
      const body: string[] = [];
      i++;
      while (i < lines.length) {
        const l = lines[i] ?? "";
        const t = l.trim();
        if (t.length >= marker.length && t === (marker[0] ?? "`").repeat(t.length)) {
          i++;
          break;
        }
        body.push(l);
        i++;
      }
      blocks.push({ t: "code", lang: (fence[2] ?? "").toLowerCase(), code: body.join("\n") });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ t: "heading", level: (heading[1] ?? "#").length as 1 | 2 | 3 | 4 | 5 | 6, c: parseInline(heading[2] ?? "") });
      i++;
      continue;
    }
    if (TABLE_ROW.test(line) && TABLE_RULE.test(lines[i + 1] ?? "") && (lines[i + 1] ?? "").includes("-")) {
      const head = splitRow(line);
      const align = splitRow(lines[i + 1] ?? "").map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : "left") as "left" | "center" | "right");
      const rows: InlineNode[][][] = [];
      i += 2;
      while (i < lines.length && TABLE_ROW.test(lines[i] ?? "")) {
        const cells = splitRow(lines[i] ?? "");
        rows.push(head.map((_, c) => parseInline(cells[c] ?? "")));
        i++;
      }
      blocks.push({ t: "table", head: head.map(parseInline), align, rows });
      continue;
    }
    const listRe = BULLET.test(line) ? BULLET : ORDERED.test(line) ? ORDERED : null;
    if (listRe) {
      const items: string[] = [];
      while (i < lines.length) {
        const l = lines[i] ?? "";
        const m = listRe.exec(l);
        if (m) items.push(m[1] ?? "");
        else if (l.trim() !== "" && /^\s+\S/.test(l) && items.length > 0 && !startsBlock(l)) items[items.length - 1] += ` ${l.trim()}`;
        else break;
        i++;
      }
      blocks.push({ t: "list", ordered: listRe === ORDERED, items: items.map(parseInline) });
      continue;
    }
    if (QUOTE.test(line)) {
      const parts: string[] = [];
      while (i < lines.length) {
        const m = QUOTE.exec(lines[i] ?? "");
        if (!m) break;
        parts.push(m[1] ?? "");
        i++;
      }
      blocks.push({ t: "quote", c: parseInline(parts.join("\n")) });
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && (lines[i] ?? "").trim() !== "" && (para.length === 0 || !startsBlock(lines[i] ?? ""))) {
      para.push((lines[i] ?? "").trim());
      i++;
    }
    blocks.push({ t: "paragraph", c: parseInline(para.join("\n")) });
  }
  return blocks;
}

export type RenderItem =
  | { kind: "block"; block: Exclude<Block, { t: "code" }> }
  | { kind: "code"; block: Extract<Block, { t: "code" }> }
  | { kind: "codegroup"; blocks: Extract<Block, { t: "code" }>[] };

/**
 * Adjacent fenced blocks that are genuinely different language variants (every block labelled,
 * all labels distinct) become one tabbed group. Nothing is synthesised: tabs are exactly the
 * fences the model wrote.
 */
export function groupCodeVariants(blocks: Block[]): RenderItem[] {
  const items: RenderItem[] = [];
  let run: Extract<Block, { t: "code" }>[] = [];
  const flush = (): void => {
    const langs = new Set(run.map((b) => b.lang));
    if (run.length >= 2 && !langs.has("") && langs.size === run.length) items.push({ kind: "codegroup", blocks: run });
    else for (const block of run) items.push({ kind: "code", block });
    run = [];
  };
  for (const block of blocks) {
    if (block.t === "code") run.push(block);
    else {
      flush();
      items.push({ kind: "block", block });
    }
  }
  flush();
  return items;
}
