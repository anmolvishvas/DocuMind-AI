import type { ReactNode } from "react";

/** Shared page title block: heading, supporting text and an optional right-aligned action slot. */
export function PageHeader({ title, description, children }: { title: string; description: string; children?: ReactNode }) {
  return (
    <header className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight text-foreground">{title}</h1>
        <p className="mt-1.5 max-w-2xl text-sm text-muted">{description}</p>
      </div>
      {children && <div className="flex shrink-0 items-end gap-2">{children}</div>}
    </header>
  );
}
