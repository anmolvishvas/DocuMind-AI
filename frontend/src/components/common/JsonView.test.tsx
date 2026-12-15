// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { JsonView } from "./JsonView";

afterEach(cleanup);

describe("JsonView", () => {
  it("keeps the exact JSON text while colouring keys, strings, numbers and literals", () => {
    const value = { name: "a", n: 3, ok: true, none: null };
    const { container } = render(<JsonView value={value} />);
    expect(container.querySelector("code")?.textContent).toBe(JSON.stringify(value, null, 2));
    expect(container.querySelectorAll("span").length).toBe(8);
  });
});
