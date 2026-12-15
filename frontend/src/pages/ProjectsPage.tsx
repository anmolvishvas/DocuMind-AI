import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { Calendar, FolderKanban, Plus, RefreshCw, UploadCloud, X } from "lucide-react";

import { getDocument, isApiError, uploadDocument } from "../api/client";
import { createProject, listProjects } from "../api/projects";
import { Dropzone } from "../components/common/Dropzone";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { PageHeader } from "../components/layout/PageHeader";
import { cn } from "../lib/utils";
import type { Project } from "../types/project";

type LoadState = "loading" | "ready" | "error";

const MAX_NAME_LENGTH = 255; // `projects.name` is String(255)

function describeError(error: unknown, action: string): string {
  if (isApiError(error)) {
    return `${action}: ${error.message}`;
  }
  return `${action}: unexpected error.`;
}

function formatDate(value: string | null | undefined): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleDateString(undefined, { dateStyle: "medium" });
}

interface CreateProjectDialogProps {
  onClose: () => void;
  onCreated: (project: Project) => void;
}

function CreateProjectDialog({ onClose, onCreated }: CreateProjectDialogProps) {
  const [name, setName] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);

  useEffect(() => {
    inputRef.current?.focus();
    return () => controllerRef.current?.abort();
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (submittingRef.current) return;
    const trimmed = name.trim();
    if (!trimmed) {
      setValidationError("Project name is required.");
      return;
    }
    if (trimmed.length > MAX_NAME_LENGTH) {
      setValidationError(`Project name must be at most ${MAX_NAME_LENGTH} characters.`);
      return;
    }
    setValidationError(null);
    setSubmitError(null);
    submittingRef.current = true;
    setSubmitting(true);
    const controller = new AbortController();
    controllerRef.current = controller;
    try {
      const project = await createProject(trimmed, controller.signal);
      onCreated(project);
    } catch (error) {
      if (controller.signal.aborted) return; // dialog closed mid-request
      setSubmitError(describeError(error, "Could not create project"));
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !submitting) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="create-project-title"
        className="w-full max-w-md rounded-xl border border-border bg-surface p-6 shadow-popover"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 id="create-project-title" className="text-lg font-semibold text-foreground">
              Create project
            </h2>
            <p className="mt-1 text-xs text-muted">A project groups the API documentation for one service.</p>
          </div>
          <Button variant="ghost" size="icon" aria-label="Close dialog" onClick={onClose} disabled={submitting}>
            <X className="h-4 w-4" />
          </Button>
        </div>
        <form onSubmit={(event) => void submit(event)} noValidate className="mt-5 space-y-4">
          <div>
            <label htmlFor="project-name" className="block text-xs font-medium text-muted">
              Project name
            </label>
            <Input
              id="project-name"
              ref={inputRef}
              value={name}
              onChange={(event) => setName(event.target.value)}
              disabled={submitting}
              aria-invalid={validationError !== null}
              aria-describedby={validationError ? "project-name-error" : undefined}
              placeholder="e.g. Payments API"
              className={cn("mt-1.5 h-10", validationError && "border-rose-500/70")}
            />
            {validationError && (
              <p id="project-name-error" role="alert" className="mt-1.5 text-xs text-rose-300">
                {validationError}
              </p>
            )}
          </div>
          {submitError && (
            <p role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {submitError}
            </p>
          )}
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="outline" onClick={onClose} disabled={submitting}>
              Cancel
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? "Creating…" : "Create"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const loadController = useRef<AbortController | null>(null);
  const createButton = useRef<HTMLButtonElement>(null);

  const load = useCallback(async () => {
    loadController.current?.abort(); // a newer load supersedes an older one (no stale overwrite)
    const controller = new AbortController();
    loadController.current = controller;
    setLoadState("loading");
    setLoadError(null);
    try {
      const result = await listProjects(controller.signal);
      if (controller.signal.aborted) return;
      setProjects(result);
      // Drop the selection if the project no longer exists.
      setActiveId((current) => (current && result.some((p) => p.id === current) ? current : null));
      setLoadState("ready");
    } catch (error) {
      if (controller.signal.aborted) return;
      setLoadError(describeError(error, "Could not load projects"));
      setLoadState("error");
    }
  }, []);

  useEffect(() => {
    void load();
    return () => loadController.current?.abort();
  }, [load]);

  const closeDialog = () => {
    setDialogOpen(false);
    createButton.current?.focus();
  };

  const handleCreated = (project: Project) => {
    setDialogOpen(false);
    setNotice(`Project "${project.name}" created.`);
    if (project.id) setActiveId(project.id);
    void load(); // refresh from the server rather than trusting local state
  };

  const active = projects.find((p) => p.id === activeId) ?? null;

  return (
    <main className="mx-auto w-full max-w-[1280px] flex-1 space-y-8 px-4 py-6 sm:px-8 sm:py-8">
      <PageHeader
        title="Projects"
        description="Each project groups the API documentation for one service. Pick a project, then upload its OpenAPI spec or reference docs."
      >
        <Button variant="outline" onClick={() => void load()} disabled={loadState === "loading"}>
          <RefreshCw className={cn("h-3.5 w-3.5", loadState === "loading" && "motion-safe:animate-spin")} aria-hidden="true" />
          Refresh
        </Button>
        <Button
          ref={createButton}
          onClick={() => {
            setNotice(null);
            setDialogOpen(true);
          }}
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          Create Project
        </Button>
      </PageHeader>

      {notice && (
        <p role="status" className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-300">
          {notice}
        </p>
      )}

      <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <section aria-labelledby="project-list-title" className="space-y-3">
          <div className="flex items-baseline justify-between">
            <h2 id="project-list-title" className="text-sm font-semibold text-foreground">
              Your projects
            </h2>
            {loadState === "ready" && projects.length > 0 && <span className="text-xs text-muted">{projects.length} total</span>}
          </div>

          {loadState === "loading" && (
            <div role="status" aria-label="Loading projects" className="grid gap-3 sm:grid-cols-2">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="h-28 rounded-xl border border-border bg-surface motion-safe:animate-pulse" />
              ))}
            </div>
          )}

          {loadState === "error" && loadError && (
            <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
              <p>{loadError}</p>
              <Button variant="outline" size="sm" className="mt-3" onClick={() => void load()}>
                Try again
              </Button>
            </div>
          )}

          {loadState === "ready" && projects.length === 0 && (
            <div className="flex flex-col items-center rounded-xl border border-dashed border-zinc-700 px-6 py-12 text-center">
              <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-brand/15 text-indigo-300">
                <FolderKanban className="h-5 w-5" aria-hidden="true" />
              </span>
              <p className="mt-3 font-semibold text-foreground">No projects yet</p>
              <p className="mt-1 text-xs text-muted">Create a project to start uploading documentation.</p>
            </div>
          )}

          {loadState === "ready" && projects.length > 0 && (
            <ul className="grid gap-3 sm:grid-cols-2">
              {projects.map((project) => {
                const selected = project.id === activeId;
                const created = formatDate(project.created_at);
                return (
                  <li key={project.id}>
                    <button
                      type="button"
                      aria-pressed={selected}
                      onClick={() => setActiveId(project.id)}
                      className={cn(
                        "group h-full w-full rounded-xl border p-4 text-left shadow-surface transition-all duration-200 hover:-translate-y-px",
                        selected
                          ? "border-brand/70 bg-brand/10 ring-1 ring-brand/40"
                          : "border-border bg-surface hover:border-zinc-600 hover:bg-zinc-900",
                      )}
                    >
                      <span className="flex items-start gap-3">
                        <span
                          aria-hidden="true"
                          className={cn(
                            "flex h-9 w-9 shrink-0 items-center justify-center rounded-lg",
                            selected ? "bg-brand text-white" : "bg-zinc-800 text-zinc-300 group-hover:text-indigo-300",
                          )}
                        >
                          <FolderKanban className="h-4 w-4" />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center justify-between gap-2">
                            <span className="truncate font-semibold text-foreground">{project.name}</span>
                            {selected && (
                              <span className="shrink-0 rounded-full bg-brand/20 px-2 py-0.5 text-[11px] font-medium text-indigo-200">Active</span>
                            )}
                          </span>
                          {project.description && <span className="mt-0.5 line-clamp-2 block text-xs text-muted">{project.description}</span>}
                        </span>
                      </span>
                      <span className="mt-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t border-border/70 pt-3 text-xs text-muted">
                        <code className="max-w-full truncate rounded bg-zinc-800/80 px-1.5 py-0.5 text-[11px] text-zinc-400" title={project.id}>
                          {project.id}
                        </code>
                        {created && (
                          <span className="inline-flex items-center gap-1">
                            <Calendar className="h-3 w-3" aria-hidden="true" />
                            Created {created}
                          </span>
                        )}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section aria-labelledby="upload-title" className="space-y-3 lg:sticky lg:top-20">
          <h2 id="upload-title" className="flex items-center gap-2 text-sm font-semibold text-foreground">
            <UploadCloud className="h-4 w-4 text-indigo-300" aria-hidden="true" />
            Upload documentation
          </h2>
          <p className="text-xs text-muted">
            {active ? (
              <>
                Uploading for <strong className="text-foreground">{active.name}</strong>. The file is validated, then
                parsed and indexed on the server; the stages below are the real processing status.
              </>
            ) : (
              "Select a project to enable uploads."
            )}
          </p>
          {/* Keyed so switching projects resets (and aborts) any in-flight upload state. */}
          <Dropzone
            key={activeId ?? "none"}
            disabled={!active}
            disabledReason="Select a project to enable uploads."
            onUpload={(file, signal) => uploadDocument(file, active?.id ?? "", signal)}
            fetchStatus={getDocument}
          />
        </section>
      </div>

      {dialogOpen && <CreateProjectDialog onClose={closeDialog} onCreated={handleCreated} />}
    </main>
  );
}
