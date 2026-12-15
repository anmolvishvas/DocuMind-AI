import { describe, expect, it } from "vitest";

import { stripCitationMarkers, uniqueCitations } from "./citations";
import { groupCodeVariants, parseInline, parseMarkdown } from "./parseMarkdown";

describe("parseMarkdown", () => {
  it("parses headings, lists, paragraphs and fences", () => {
    const blocks = parseMarkdown("# Title\n\nHello **world**\n\n- a\n- b\n\n1. one\n2. two\n\n```python\nx = 1\n  y = 2\n```");
    expect(blocks.map((b) => b.t)).toEqual(["heading", "paragraph", "list", "list", "code"]);
    expect(blocks[4]).toEqual({ t: "code", lang: "python", code: "x = 1\n  y = 2" });
    expect(blocks[3]).toMatchObject({ ordered: true });
  });

  it("treats an unterminated fence as code (streaming)", () => {
    expect(parseMarkdown("```js\nconst a = 1;")).toEqual([{ t: "code", lang: "js", code: "const a = 1;" }]);
  });

  it("only links http(s)/mailto", () => {
    expect(parseInline("[x](javascript:alert(1))")).toEqual([{ t: "text", v: "[x](javascript:alert(1))" }]);
    expect(parseInline("[x](https://a.io)")[0]).toMatchObject({ t: "link", href: "https://a.io" });
  });

  it("groups only distinct, labelled adjacent fences into tabs", () => {
    const group = groupCodeVariants(parseMarkdown("```python\na\n```\n\n```bash\nb\n```"));
    expect(group).toHaveLength(1);
    expect(group[0]?.kind).toBe("codegroup");
    expect(groupCodeVariants(parseMarkdown("```json\na\n```\n```json\nb\n```")).map((i) => i.kind)).toEqual(["code", "code"]);
    expect(groupCodeVariants(parseMarkdown("```\na\n```\n```sh\nb\n```")).map((i) => i.kind)).toEqual(["code", "code"]);
  });
});

describe("citations helpers", () => {
  it("strips markers, including a half-streamed one", () => {
    expect(stripCitationMarkers("Use GET. [Doc: a.yaml | Route: GET /x]")).toBe("Use GET.");
    expect(stripCitationMarkers("Use GET. [Doc: a.ya", true)).toBe("Use GET.");
    expect(stripCitationMarkers("See [1] ok")).toBe("See [1] ok");
  });
  it("dedupes by chunk_id", () => {
    const c = { document_id: "d", document_filename: "f", http_method: null, route_path: null };
    expect(uniqueCitations([{ ...c, chunk_id: "1" }, { ...c, chunk_id: "1" }, { ...c, chunk_id: "2" }])).toHaveLength(2);
  });
});

describe("parseMarkdown tables", () => {
  it("parses a pipe table with alignment", () => {
    const [block] = parseMarkdown("| Name | Type |\n| :--- | ---: |\n| id | `int` |\n| tag | string |");
    expect(block?.t).toBe("table");
    if (block?.t !== "table") return;
    expect(block.head).toHaveLength(2);
    expect(block.align).toEqual(["left", "right"]);
    expect(block.rows).toHaveLength(2);
  });

  it("does not treat a lone pipe line as a table", () => {
    expect(parseMarkdown("| just text |")[0]?.t).toBe("paragraph");
  });
});
