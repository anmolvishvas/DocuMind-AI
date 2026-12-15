// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { SchemaViewer } from "./SchemaViewer";

afterEach(cleanup);

const badges = (el: HTMLElement) => within(el).getAllByTestId("type-badge").map((b) => b.textContent);

describe("SchemaViewer", () => {
  it("renders string, integer and boolean properties with type badges", () => {
    render(
      <SchemaViewer
        schema={{
          type: "object",
          properties: { name: { type: "string" }, age: { type: "integer" }, active: { type: "boolean" } },
        }}
      />,
    );
    expect(badges(screen.getByRole("treeitem", { name: "name" }))).toEqual(["string"]);
    expect(badges(screen.getByRole("treeitem", { name: "age" }))).toEqual(["integer"]);
    expect(badges(screen.getByRole("treeitem", { name: "active" }))).toEqual(["boolean"]);
    expect(badges(screen.getByRole("treeitem", { name: "schema" }))[0]).toBe("object");
  });

  it("renders number and null types, including type unions", () => {
    render(
      <SchemaViewer schema={{ type: "object", properties: { price: { type: "number" }, note: { type: ["string", "null"] } } }} />,
    );
    expect(badges(screen.getByRole("treeitem", { name: "price" }))).toEqual(["number"]);
    expect(badges(screen.getByRole("treeitem", { name: "note" }))).toEqual(["string", "null"]);
  });

  it("renders nested object properties", () => {
    render(
      <SchemaViewer
        schema={{ type: "object", properties: { address: { type: "object", properties: { city: { type: "string" } } } } }}
      />,
    );
    expect(screen.getByText("address")).toBeTruthy();
    expect(screen.getByText("city")).toBeTruthy();
  });

  it("collapses and expands nested objects", async () => {
    render(
      <SchemaViewer
        schema={{ type: "object", properties: { address: { type: "object", properties: { city: { type: "string" } } } } }}
      />,
    );
    const toggle = screen.getByRole("button", { name: "Collapse address" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    await userEvent.click(toggle);
    expect(screen.queryByText("city")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Expand address" }));
    expect(screen.getByText("city")).toBeTruthy();
  });

  it("starts deeper levels collapsed according to defaultExpandDepth", () => {
    render(
      <SchemaViewer
        defaultExpandDepth={1}
        schema={{ type: "object", properties: { a: { type: "object", properties: { b: { type: "string" } } } } }}
      />,
    );
    expect(screen.getByText("a")).toBeTruthy();
    expect(screen.queryByText("b")).toBeNull();
  });

  it("shows the item type of arrays and renders object items", () => {
    render(
      <SchemaViewer
        schema={{
          type: "object",
          properties: {
            tags: { type: "array", items: { type: "string" } },
            users: { type: "array", items: { type: "object", properties: { id: { type: "integer" } } } },
          },
        }}
      />,
    );
    expect(within(screen.getByRole("treeitem", { name: "tags" })).getByText("of string")).toBeTruthy();
    expect(within(screen.getByRole("treeitem", { name: "users" })).getByText("of object")).toBeTruthy();
    expect(screen.getByText("id")).toBeTruthy();
  });

  it("marks required properties distinctly", () => {
    render(
      <SchemaViewer
        schema={{ type: "object", required: ["id"], properties: { id: { type: "string" }, nick: { type: "string" } } }}
      />,
    );
    expect(within(screen.getByRole("treeitem", { name: "id" })).getByTestId("required-marker")).toBeTruthy();
    expect(within(screen.getByRole("treeitem", { name: "nick" })).queryByTestId("required-marker")).toBeNull();
  });

  it.each([[undefined], [null], [{}]])("renders a placeholder for an empty schema (%j)", (schema) => {
    render(<SchemaViewer schema={schema} />);
    expect(screen.getByText("No schema defined.")).toBeTruthy();
  });

  it.each([[42], ["string"], [[1, 2]], [{ type: 5, properties: "x", items: 7, required: "id" }], [{ properties: { a: 1, b: null } }]])(
    "does not crash on unsupported structure %j",
    (schema) => {
      expect(() => render(<SchemaViewer schema={schema} />)).not.toThrow();
    },
  );

  it("handles boolean schemas", () => {
    render(<SchemaViewer schema={{ type: "object", properties: { any: true, none: false } }} />);
    expect(badges(screen.getByRole("treeitem", { name: "any" }))).toEqual(["any"]);
    expect(badges(screen.getByRole("treeitem", { name: "none" }))).toEqual(["never"]);
  });

  it("resolves a $ref from definitions", () => {
    render(
      <SchemaViewer
        schema={{ type: "object", properties: { owner: { $ref: "#/components/schemas/User" } } }}
        definitions={{ "#/components/schemas/User": { type: "object", properties: { email: { type: "string" } } } }}
      />,
    );
    expect(screen.getByText("email")).toBeTruthy();
  });

  it("flags an unresolved $ref without crashing", () => {
    render(<SchemaViewer schema={{ type: "object", properties: { owner: { $ref: "#/nope/Missing" } } }} />);
    expect(screen.getByText("unresolved reference")).toBeTruthy();
  });

  it("stops at a recursive $ref instead of looping", () => {
    const ref = "#/components/schemas/Node";
    render(
      <SchemaViewer
        schema={{ $ref: ref }}
        definitions={{
          [ref]: { type: "object", properties: { value: { type: "string" }, next: { $ref: ref } } },
        }}
        defaultExpandDepth={50}
      />,
    );
    expect(screen.getByText("value")).toBeTruthy();
    expect(screen.getByText("circular reference")).toBeTruthy();
  });

  it("handles mutually recursive refs", () => {
    const a = "#/A";
    const b = "#/B";
    render(
      <SchemaViewer
        schema={{ $ref: a }}
        definitions={{
          [a]: { type: "object", properties: { b: { $ref: b } } },
          [b]: { type: "object", properties: { a: { $ref: a } } },
        }}
        defaultExpandDepth={50}
      />,
    );
    expect(screen.getByText("circular reference")).toBeTruthy();
  });
});
