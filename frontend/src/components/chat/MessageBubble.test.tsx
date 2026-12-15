// @vitest-environment jsdom
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ChatMessage, Citation } from "../../types/chat";
import { MessageBubble } from "./MessageBubble";

afterEach(cleanup);

const msg = (over: Partial<ChatMessage>): ChatMessage => ({ id: "m", role: "assistant", content: "", status: "done", citations: [], ...over });
const CITE: Citation = { document_id: "d1", document_filename: "pets.yaml", http_method: "GET", route_path: "/pets", chunk_id: "c1" };

describe("MessageBubble", () => {
  it("renders a user message as plain text", () => {
    render(<MessageBubble message={msg({ role: "user", content: "How do I **list** pets?" })} />);
    const article = screen.getByRole("article", { name: "Your message" });
    expect(article.textContent).toContain("How do I **list** pets?");
    expect(screen.queryByRole("button", { name: "Copy response" })).toBeNull();
  });

  it("renders an assistant message with a copy button", () => {
    render(<MessageBubble message={msg({ content: "Hello there" })} />);
    expect(screen.getByRole("article", { name: "Assistant message" }).textContent).toContain("Hello there");
    expect(screen.getByRole("button", { name: "Copy response" })).toBeTruthy();
  });

  it("renders markdown: headings, lists, inline code, emphasis", () => {
    render(<MessageBubble message={msg({ content: "## Pets\n\n- one with `id`\n- **two**\n\n1. first" })} />);
    expect(screen.getByRole("heading", { level: 2, name: "Pets" })).toBeTruthy();
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByText("id").tagName).toBe("CODE");
    expect(screen.getByText("two").tagName).toBe("STRONG");
  });

  it("renders a code block with language label and preserved indentation", () => {
    render(<MessageBubble message={msg({ content: "```python\nif x:\n    run()\n```" })} />);
    expect(screen.getByText("python")).toBeTruthy();
    expect(document.querySelector("pre code")?.textContent).toBe("if x:\n    run()");
  });

  it("copies code and shows feedback", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(navigator.clipboard, "writeText");
    render(<MessageBubble message={msg({ content: "```bash\ncurl /pets\n```" })} />);
    await user.click(screen.getByRole("button", { name: "Copy code" }));
    expect(spy).toHaveBeenCalledWith("curl /pets");
    await waitFor(() => expect(screen.getByText("Copied")).toBeTruthy());
  });

  it("shows language tabs only for real variants and switches between them", async () => {
    const user = userEvent.setup();
    render(<MessageBubble message={msg({ content: "```python\nprint(1)\n```\n\n```javascript\nconsole.log(1)\n```" })} />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["python", "javascript"]);
    expect(document.querySelector("pre code")?.textContent).toBe("print(1)");
    await user.click(screen.getByRole("tab", { name: "javascript" }));
    expect(document.querySelector("pre code")?.textContent).toBe("console.log(1)");
  });

  it("renders citation chips, hides markers in the text, and reports clicks", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    const m = msg({ content: "Use GET [Doc: pets.yaml | Route: GET /pets]", citations: [CITE] });
    render(<MessageBubble message={m} onSelectCitation={onSelect} selectedChunkId="c1" />);
    expect(screen.getByRole("article").textContent).not.toContain("[Doc:");
    const chip = within(screen.getByRole("group", { name: "Sources" })).getByRole("button");
    expect(chip.textContent).toContain("/pets");
    expect(chip.getAttribute("aria-pressed")).toBe("true");
    await user.click(chip);
    expect(onSelect).toHaveBeenCalledWith(m, CITE);
  });

  it("handles empty and partially streamed messages", () => {
    const { rerender } = render(<MessageBubble message={msg({ status: "streaming", content: "" })} />);
    expect(screen.getByRole("status").textContent).toContain("Thinking");
    rerender(<MessageBubble message={msg({ status: "streaming", content: "Partial [Doc: pe\n\n```js\nlet a" })} />);
    expect(screen.getByRole("article").textContent).toContain("Partial");
    expect(screen.queryByRole("button", { name: "Copy response" })).toBeNull();
    rerender(<MessageBubble message={msg({ status: "done", content: "" })} />);
    expect(screen.getByText(/empty answer/)).toBeTruthy();
  });

  it("shows an error note", () => {
    render(<MessageBubble message={msg({ status: "error", content: "half", error: "Connection lost." })} />);
    expect(screen.getByRole("alert").textContent).toContain("Connection lost.");
  });
});
