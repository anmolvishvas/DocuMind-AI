import colors from "tailwindcss/colors";

/**
 * Design tokens from docs/DESIGN.md §2.2–2.3.
 * Neutral = Zinc, brand = Indigo, HTTP methods use the documented semantic colors.
 * Semantic surface colors resolve through CSS variables (see src/index.css) so
 * dark (default) and light themes share the same utility names.
 *
 * @type {import('tailwindcss').Config}
 */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        zinc: {
          50: "rgb(var(--zinc-50) / <alpha-value>)",
          100: "rgb(var(--zinc-100) / <alpha-value>)",
          200: "rgb(var(--zinc-200) / <alpha-value>)",
          300: "rgb(var(--zinc-300) / <alpha-value>)",
          400: "rgb(var(--zinc-400) / <alpha-value>)",
          500: "rgb(var(--zinc-500) / <alpha-value>)",
          600: "rgb(var(--zinc-600) / <alpha-value>)",
          700: "rgb(var(--zinc-700) / <alpha-value>)",
          800: "rgb(var(--zinc-800) / <alpha-value>)",
          900: "rgb(var(--zinc-900) / <alpha-value>)",
          950: "rgb(var(--zinc-950) / <alpha-value>)",
        },
        brand: {
          DEFAULT: colors.indigo[500],
          hover: colors.indigo[600],
          glow: colors.indigo[400],
        },
        background: "rgb(var(--color-background) / <alpha-value>)",
        surface: "rgb(var(--color-surface) / <alpha-value>)",
        border: "rgb(var(--color-border) / <alpha-value>)",
        foreground: "rgb(var(--color-foreground) / <alpha-value>)",
        muted: "rgb(var(--color-muted) / <alpha-value>)",
        method: {
          get: colors.emerald[500],
          post: colors.blue[500],
          put: colors.amber[500],
          patch: colors.orange[500],
          delete: colors.rose[500],
        },
      },
      fontFamily: {
        sans: ["Inter", "-apple-system", "BlinkMacSystemFont", "Segoe UI", "sans-serif"],
        mono: ["JetBrains Mono", "Fira Code", "ui-monospace", "monospace"],
      },
      boxShadow: {
        surface: "0 1px 3px 0 rgba(0, 0, 0, 0.3)",
        popover: "0 10px 25px -5px rgba(0, 0, 0, 0.5)",
      },
    },
  },
  plugins: [],
};
