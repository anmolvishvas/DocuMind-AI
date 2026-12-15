import { defineConfig } from "vitest/config";

// Pure-logic tests run in node; component tests opt in with `// @vitest-environment jsdom`.
export default defineConfig({
  test: { environment: "node", include: ["src/**/*.test.{ts,tsx}"] },
});
