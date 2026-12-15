import { ChevronDown, FolderKanban } from "lucide-react";

import type { Project } from "../../types/project";

/** Labelled project picker shared by the Explorer and the Assistant. */
export function ProjectSelect({ id, projects, value, onChange }: { id: string; projects: readonly Project[]; value: string; onChange: (id: string) => void }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-xs font-medium text-muted">
        Project
      </label>
      <div className="relative">
        <FolderKanban aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
        <select
          id={id}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          className="h-9 w-full min-w-[12rem] appearance-none rounded-lg border border-border bg-surface pl-9 pr-9 text-sm text-foreground transition-colors hover:border-zinc-600 sm:w-auto"
        >
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <ChevronDown aria-hidden="true" className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
      </div>
    </div>
  );
}
