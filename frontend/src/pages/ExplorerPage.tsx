import { Check, Copy, Search, SearchX, FileQuestion } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { isApiError } from "../api/client";
import { getEndpointDetails, listAllEndpoints } from "../api/endpoints";
import { listProjects } from "../api/projects";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Skeleton } from "../components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { cn } from "../lib/utils";
import { PageHeader } from "../components/layout/PageHeader";
import { ProjectSelect } from "../components/layout/ProjectSelect";
import { METHOD_ACTIVE, MethodBadge } from "../components/explorer/MethodBadge";
import { SchemaViewer } from "../components/explorer/SchemaViewer";
import { collectTags, filterEndpoints } from "../components/explorer/filterEndpoints";
import type {
  ContentSchema,
  EndpointDetails,
  EndpointSummary,
} from "../types/endpoint";
import type { Project } from "../types/project";

const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;

type Remote<T> = { state: "loading" } | { state: "error"; message: string } | { state: "ready"; data: T };

function describeError(error: unknown, action: string): string {
  return isApiError(error) ? `${action}: ${error.message}` : `${action}: unexpected error.`;
}

/** Load `fetcher(key)` whenever `key` changes; stale or aborted results are discarded. */
function useRemote<T>(key: string | null, fetcher: (key: string, signal: AbortSignal) => Promise<T>, action: string) {
  const [result, setResult] = useState<Remote<T>>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (key === null) return;
    const controller = new AbortController();
    setResult({ state: "loading" });
    fetcher(key, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setResult({ state: "ready", data });
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setResult({ state: "error", message: describeError(error, action) });
      },
    );
    return () => controller.abort();
    // `fetcher` and `action` are module-level / constant at every call site.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, attempt]);
  return { result, retry: () => setAttempt((n) => n + 1) };
}

function Chip({ active, onClick, children, activeClass }: { active: boolean; onClick: () => void; children: string; activeClass?: string }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        "rounded-md border px-2 py-0.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-glow",
        active ? (activeClass ?? "border-brand/60 bg-brand/20 text-indigo-200") : "border-border bg-background/40 text-muted hover:border-zinc-600 hover:text-foreground",
      )}
    >
      {children}
    </button>
  );
}

function toggled(set: ReadonlySet<string>, value: string): Set<string> {
  const next = new Set(set);
  if (!next.delete(value)) next.add(value);
  return next;
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={label}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
    </Button>
  );
}

function statusClass(code: string): string {
  if (code.startsWith("2")) return "text-emerald-300";
  if (code.startsWith("3")) return "text-sky-300";
  if (code.startsWith("4")) return "text-amber-300";
  if (code.startsWith("5")) return "text-rose-300";
  return "text-zinc-400";
}

function statusDot(code: string): string {
  if (code.startsWith("2")) return "bg-emerald-400";
  if (code.startsWith("3")) return "bg-sky-400";
  if (code.startsWith("4")) return "bg-amber-400";
  if (code.startsWith("5")) return "bg-rose-400";
  return "bg-zinc-500";
}

function ContentSchemas({ content, definitions }: { content: ContentSchema[]; definitions: Record<string, unknown> }) {
  if (content.length === 0) return <p className="text-sm text-muted">No content declared.</p>;
  const [first] = content;
  if (content.length === 1 && first) {
    return (
      <div className="space-y-2">
        <Badge variant="outline" className="font-mono">{first.media_type}</Badge>
        <SchemaViewer schema={first.schema_definition} definitions={definitions} rootName="body" />
      </div>
    );
  }
  return (
    <Tabs defaultValue={content[0]?.media_type}>
      <TabsList className="h-8 max-w-full overflow-x-auto">
        {content.map((c) => (
          <TabsTrigger key={c.media_type} value={c.media_type} className="font-mono text-xs">{c.media_type}</TabsTrigger>
        ))}
      </TabsList>
      {content.map((c) => (
        <TabsContent key={c.media_type} value={c.media_type} className="mt-3">
          <SchemaViewer schema={c.schema_definition} definitions={definitions} rootName="body" />
        </TabsContent>
      ))}
    </Tabs>
  );
}

function ParametersList({ details }: { details: EndpointDetails }) {
  if (details.parameters.length === 0) return <p className="text-sm text-muted">This endpoint declares no parameters.</p>;
  return (
    <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border bg-background/40">
      {details.parameters.map((p) => (
        <li key={`${p.location}:${p.name}`} className="space-y-2 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="break-all font-mono text-sm font-medium text-foreground">{p.name}</span>
            {p.required && <span className="text-sm font-bold leading-none text-rose-400" title="Required">*<span className="sr-only">required</span></span>}
            <Badge variant="secondary">{p.location}</Badge>
          </div>
          {p.description && <p className="text-xs text-muted">{p.description}</p>}
          {p.schema_definition !== null && (
            <SchemaViewer schema={p.schema_definition} definitions={details.recursive_schemas} rootName={p.name} defaultExpandDepth={1} />
          )}
        </li>
      ))}
    </ul>
  );
}

function ResponsesTabs({ details }: { details: EndpointDetails }) {
  const defs = details.recursive_schemas;
  if (details.responses.length === 0) return <p className="text-sm text-muted">No responses documented.</p>;
  return (
    <Tabs defaultValue={details.responses[0]?.status_code}>
      <TabsList className="h-auto max-w-full flex-wrap">
        {details.responses.map((r) => (
          <TabsTrigger key={r.status_code} value={r.status_code} className="font-mono">
            <span aria-hidden="true" className={cn("h-1.5 w-1.5 rounded-full", statusDot(r.status_code))} />
            <span className={statusClass(r.status_code)}>{r.status_code}</span>
          </TabsTrigger>
        ))}
      </TabsList>
      {details.responses.map((r) => (
        <TabsContent key={r.status_code} value={r.status_code} className="space-y-3">
          {r.description && <p className="text-sm text-foreground">{r.description}</p>}
          <ContentSchemas content={r.content} definitions={defs} />
        </TabsContent>
      ))}
    </Tabs>
  );
}

function EndpointDetail({ details }: { details: EndpointDetails }) {
  const requestRequired = details.request_body?.required === true;
  return (
    <div>
      <header className="space-y-3 border-b border-border bg-background/30 px-5 pb-5 pt-5">
        <div className="flex min-w-0 items-center gap-3">
          <MethodBadge method={details.method} />
          <h2 className="min-w-0 break-all font-mono text-lg font-semibold tracking-tight text-foreground">{details.path}</h2>
          <CopyButton value={details.path} label="Copy path" />
        </div>
        {details.summary && <p className="text-sm font-medium text-foreground">{details.summary}</p>}
        {details.description && <p className="whitespace-pre-line break-words text-sm leading-relaxed text-muted">{details.description}</p>}
        <div className="flex flex-wrap items-center gap-2">
          {details.tags.map((tag) => (
            <Badge key={tag} variant="default">{tag}</Badge>
          ))}
          {details.operation_id && <Badge variant="outline" className="font-mono">{details.operation_id}</Badge>}
          {details.document.filename && <Badge variant="outline">{details.document.filename}</Badge>}
        </div>
      </header>

      <Tabs defaultValue="responses" className="px-5 pb-5 pt-4">
        <TabsList>
          <TabsTrigger value="parameters">Parameters <Badge variant="secondary" className="px-1.5">{details.parameters.length}</Badge></TabsTrigger>
          <TabsTrigger value="request">Request {requestRequired && <span className="text-rose-400">*</span>}</TabsTrigger>
          <TabsTrigger value="responses">Responses <Badge variant="secondary" className="px-1.5">{details.responses.length}</Badge></TabsTrigger>
        </TabsList>
        <TabsContent value="parameters"><ParametersList details={details} /></TabsContent>
        <TabsContent value="request" className="space-y-3">
          {details.request_body ? (
            <>
              {details.request_body.description && <p className="text-sm text-muted">{details.request_body.description}</p>}
              {requestRequired && <Badge variant="destructive">Body required</Badge>}
              <ContentSchemas content={details.request_body.content} definitions={details.recursive_schemas} />
            </>
          ) : (
            <p className="text-sm text-muted">This endpoint declares no request body.</p>
          )}
        </TabsContent>
        <TabsContent value="responses"><ResponsesTabs details={details} /></TabsContent>
      </Tabs>
    </div>
  );
}

function EmptyState({ icon, title, children }: { icon: JSX.Element; title: string; children?: React.ReactNode }) {
  return (
    <div className="flex h-full min-h-[12rem] flex-col items-center justify-center gap-2 p-8 text-center text-sm text-muted">
      <div className="mb-1 flex h-12 w-12 items-center justify-center rounded-xl bg-zinc-800/70 text-zinc-500">{icon}</div>
      <p className="font-medium text-foreground">{title}</p>
      {children}
    </div>
  );
}

function DetailPanel({ projectId, endpointId }: { projectId: string; endpointId: string | null }) {
  const key = endpointId === null ? null : `${projectId}/${endpointId}`;
  const { result, retry } = useRemote<EndpointDetails>(
    key,
    (k, signal) => {
      const [pid, eid] = k.split("/") as [string, string];
      return getEndpointDetails(pid, eid, signal);
    },
    "Could not load endpoint",
  );
  if (endpointId === null) {
    return (
      <EmptyState icon={<FileQuestion className="h-6 w-6" />} title="No endpoint selected">
        <p>Select an endpoint to see its request and response schemas.</p>
      </EmptyState>
    );
  }
  if (result.state === "loading") {
    return (
      <div role="status" aria-label="Loading endpoint" className="space-y-4 p-5">
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-4 w-1/2" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }
  if (result.state === "error") {
    return (
      <div role="alert" className="m-5 flex items-center justify-between gap-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
        <span>{result.message}</span>
        <Button variant="outline" size="sm" onClick={retry}>Retry</Button>
      </div>
    );
  }
  return <EndpointDetail details={result.data} />;
}

function EndpointBrowser({ projectId }: { projectId: string }) {
  const { result, retry } = useRemote<EndpointSummary[]>(projectId, listAllEndpoints, "Could not load endpoints");
  const [query, setQuery] = useState("");
  const [methods, setMethods] = useState<ReadonlySet<string>>(new Set());
  const [tags, setTags] = useState<ReadonlySet<string>>(new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const detailRef = useRef<HTMLElement>(null);

  useEffect(() => {
    detailRef.current?.scrollTo?.({ top: 0 });
    // Stacked (small-screen) layout: bring the freshly chosen endpoint's details into view.
    if (selectedId !== null && window.matchMedia?.("(max-width: 1023px)").matches) {
      detailRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    }
  }, [selectedId]);

  const all = result.state === "ready" ? result.data : null;
  const availableTags = useMemo(() => (all ? collectTags(all) : []), [all]);
  const visible = useMemo(() => (all ? filterEndpoints(all, { query, methods, tags }) : []), [all, query, methods, tags]);
  const hasFilters = query !== "" || methods.size > 0 || tags.size > 0;
  const clear = () => {
    setQuery("");
    setMethods(new Set());
    setTags(new Set());
  };

  let list: JSX.Element;
  if (result.state === "loading") {
    list = (
      <div role="status" aria-label="Loading endpoints" className="space-y-px">
        {Array.from({ length: 8 }, (_, i) => (
          <div key={i} className="flex items-center gap-3 px-3 py-3">
            <Skeleton className="h-5 w-14" />
            <div className="flex-1 space-y-1.5">
              <Skeleton className="h-4 w-2/3" />
              <Skeleton className="h-3 w-1/2" />
            </div>
          </div>
        ))}
      </div>
    );
  } else if (result.state === "error") {
    list = (
      <div role="alert" className="m-3 flex items-center justify-between gap-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-300">
        <span>{result.message}</span>
        <Button variant="outline" size="sm" onClick={retry}>Retry</Button>
      </div>
    );
  } else if (result.data.length === 0) {
    list = (
      <EmptyState icon={<FileQuestion className="h-6 w-6" />} title="No endpoints yet">
        <p>Upload an OpenAPI spec to this project and its endpoints will appear here.</p>
      </EmptyState>
    );
  } else if (visible.length === 0) {
    list = (
      <EmptyState icon={<SearchX className="h-6 w-6" />} title="No endpoints match your filters">
        <p>Try a different search term or clear the filters.</p>
        {hasFilters && <Button variant="outline" size="sm" onClick={clear}>Clear filters</Button>}
      </EmptyState>
    );
  } else {
    list = (
      <ul aria-label="Endpoints" className="divide-y divide-border/60">
        {visible.map((endpoint) => {
          const selected = endpoint.endpoint_id === selectedId;
          return (
            <li key={endpoint.endpoint_id}>
              <button
                type="button"
                aria-current={selected ? "true" : undefined}
                onClick={() => setSelectedId(endpoint.endpoint_id)}
                className={cn(
                  "flex w-full min-w-0 items-start gap-3 border-l-2 px-3 py-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-brand-glow",
                  selected ? "border-l-brand bg-brand/10" : "border-l-transparent hover:bg-zinc-800/40",
                )}
              >
                <MethodBadge method={endpoint.method} />
                <span className="min-w-0">
                  <span className="block break-all font-mono text-[13px] text-foreground">{endpoint.path}</span>
                  {(endpoint.summary ?? endpoint.description) && (
                    <span className="mt-0.5 block truncate text-xs text-muted">{endpoint.summary ?? endpoint.description}</span>
                  )}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[minmax(340px,2fr)_minmax(0,3fr)]">
      <aside className="flex max-h-[32rem] min-h-[18rem] flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-surface lg:h-[calc(100dvh-14rem)] lg:max-h-none">
        <div className="space-y-3 border-b border-border bg-surface p-3">
          <div className="relative">
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
            <Input
              type="search"
              aria-label="Search endpoints"
              placeholder="Search by path, method or summary…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="pl-9"
            />
          </div>
          <div role="group" aria-label="Filter by method" className="flex flex-wrap gap-1.5">
            {METHODS.map((m) => (
              <Chip key={m} active={methods.has(m)} activeClass={METHOD_ACTIVE[m]} onClick={() => setMethods((s) => toggled(s, m))}>{m}</Chip>
            ))}
          </div>
          {availableTags.length > 0 && (
            <div role="group" aria-label="Filter by tag" className="flex flex-wrap gap-1.5">
              {availableTags.map((t) => (
                <Chip key={t} active={tags.has(t)} onClick={() => setTags((s) => toggled(s, t))}>{t}</Chip>
              ))}
            </div>
          )}
          <div className="flex items-center justify-between text-xs text-muted">
            <span>{all ? `${visible.length} of ${all.length} endpoints` : "\u00a0"}</span>
            {hasFilters && <button type="button" onClick={clear} className="underline hover:text-foreground">Clear filters</button>}
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">{list}</div>
      </aside>
      <section
        ref={detailRef}
        aria-label="Endpoint details"
        className="min-h-[24rem] min-w-0 scroll-mt-20 overflow-y-auto rounded-xl border border-border bg-surface shadow-surface lg:h-[calc(100dvh-14rem)]"
      >
        <DetailPanel projectId={projectId} endpointId={selectedId} />
      </section>
    </div>
  );
}

export default function ExplorerPage() {
  const { result, retry } = useRemote<Project[]>("projects", (_k, signal) => listProjects(signal), "Could not load projects");
  const [chosen, setChosen] = useState<string | null>(null);
  const projects = result.state === "ready" ? result.data : [];
  const projectId = chosen && projects.some((p) => p.id === chosen) ? chosen : (projects[0]?.id ?? null);

  return (
    <main className="mx-auto flex w-full max-w-[1600px] flex-1 flex-col gap-5 px-4 py-6 sm:px-8 sm:py-8">
      <PageHeader title="API Explorer" description="Browse a project's endpoints and inspect their request and response schemas.">
        {projects.length > 0 && <ProjectSelect id="explorer-project" projects={projects} value={projectId ?? ""} onChange={setChosen} />}
      </PageHeader>

      {result.state === "loading" && <div role="status" aria-label="Loading projects" className="text-sm text-muted">Loading projects…</div>}
      {result.state === "error" && (
        <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-300">
          {result.message}
          <button type="button" onClick={retry} className="ml-3 underline">Retry</button>
        </div>
      )}
      {result.state === "ready" && projectId === null && (
        <p className="rounded-xl border border-dashed border-zinc-700 p-10 text-center text-sm text-muted">Create a project and upload an OpenAPI spec to explore its endpoints.</p>
      )}
      {projectId !== null && <EndpointBrowser key={projectId} projectId={projectId} />}
    </main>
  );
}
