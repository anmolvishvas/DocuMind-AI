import { FolderKanban, MessageSquareText, Moon, Network, Sparkles, Sun } from "lucide-react";
import { useState } from "react";
import type { ComponentType } from "react";

import AssistantPage from "./pages/AssistantPage";
import ExplorerPage from "./pages/ExplorerPage";
import ProjectsPage from "./pages/ProjectsPage";
import { useTheme } from "./lib/theme";
import { cn } from "./lib/utils";

type View = "projects" | "explorer" | "assistant";

const TABS: ReadonlyArray<{ id: View; label: string; Icon: ComponentType<{ className?: string }> }> = [
  { id: "projects", label: "Projects", Icon: FolderKanban },
  { id: "explorer", label: "API Explorer", Icon: Network },
  { id: "assistant", label: "Assistant", Icon: MessageSquareText },
];

export default function App() {
  const [view, setView] = useState<View>("projects");
  const [theme, toggleTheme] = useTheme();
  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-40 h-14 shrink-0 border-b border-border bg-background/85 backdrop-blur">
        <div className="mx-auto flex h-full max-w-[1600px] items-center gap-3 px-4 sm:gap-6 sm:px-8">
          <div className="flex shrink-0 items-center gap-2 font-semibold tracking-tight text-foreground">
            <span aria-hidden="true" className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-white">
              <Sparkles className="h-4 w-4" />
            </span>
            <span className="hidden sm:inline">DocuMind AI</span>
          </div>
          <nav aria-label="Primary" className="flex min-w-0 items-center gap-1 overflow-x-auto">
            {TABS.map(({ id, label, Icon }) => {
              const active = view === id;
              return (
                <button
                  key={id}
                  type="button"
                  aria-current={active ? "page" : undefined}
                  onClick={() => setView(id)}
                  className={cn(
                    "flex shrink-0 items-center gap-2 whitespace-nowrap rounded-lg px-3 py-1.5 text-sm font-medium transition-colors",
                    active ? "bg-brand/15 text-indigo-200 ring-1 ring-inset ring-brand/30" : "text-muted hover:bg-zinc-800/70 hover:text-foreground",
                  )}
                >
                  <Icon className="h-4 w-4" aria-hidden="true" />
                  {label}
                </button>
              );
            })}
          </nav>
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            title={theme === "dark" ? "Light theme" : "Dark theme"}
            className="ml-auto flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted transition-colors hover:bg-zinc-800/70 hover:text-foreground"
          >
            {theme === "dark" ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
          </button>
        </div>
      </header>
      {view === "projects" ? <ProjectsPage /> : view === "explorer" ? <ExplorerPage /> : <AssistantPage />}
    </div>
  );
}
