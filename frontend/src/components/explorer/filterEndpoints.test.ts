import { describe, expect, it } from "vitest";

import type { EndpointSummary } from "../../types/endpoint";
import { collectTags, filterEndpoints } from "./filterEndpoints";

const make = (over: Partial<EndpointSummary>): EndpointSummary => ({
  endpoint_id: over.path ?? "x",
  method: "GET",
  path: "/x",
  summary: null,
  description: null,
  operation_id: null,
  tags: [],
  document: { document_id: "d", filename: null },
  ...over,
});
const none = new Set<string>();
const DATA = [
  make({ path: "/pets", method: "GET", summary: "List pets", tags: ["pets"] }),
  make({ path: "/pets", method: "POST", summary: "Create pet", tags: ["pets"], operation_id: "addPet" }),
  make({ path: "/users/{id}", method: "DELETE", tags: ["users", "admin"] }),
];

describe("filterEndpoints", () => {
  it("returns everything with no filters", () => {
    expect(filterEndpoints(DATA, { query: "", methods: none, tags: none })).toHaveLength(3);
  });
  it("searches path, method, summary and operation id, all terms required", () => {
    const q = (query: string) => filterEndpoints(DATA, { query, methods: none, tags: none }).length;
    expect(q("USERS")).toBe(1);
    expect(q("post")).toBe(1);
    expect(q("list")).toBe(1);
    expect(q("addpet")).toBe(1);
    expect(q("get pets")).toBe(1);
    expect(q("zzz")).toBe(0);
  });
  it("filters by method and tag and combines them", () => {
    expect(filterEndpoints(DATA, { query: "", methods: new Set(["POST", "DELETE"]), tags: none })).toHaveLength(2);
    expect(filterEndpoints(DATA, { query: "", methods: none, tags: new Set(["admin"]) })).toHaveLength(1);
    expect(filterEndpoints(DATA, { query: "", methods: new Set(["GET"]), tags: new Set(["users"]) })).toHaveLength(0);
  });
  it("collects sorted distinct tags", () => {
    expect(collectTags(DATA)).toEqual(["admin", "pets", "users"]);
  });
});
