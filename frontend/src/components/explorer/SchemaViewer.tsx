import { Check, ChevronRight, ChevronsDownUp, ChevronsUpDown, Copy } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "../../lib/utils";
import { JsonView } from "../common/JsonView";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";

/** Maximum nesting rendered, a backstop in addition to `$ref` cycle detection. */
const MAX_DEPTH = 24;
const COMBINATORS = ["allOf", "oneOf", "anyOf"] as const;

type Json = Record<string, unknown>;
interface Command {
  n: number;
  open: boolean;
}

export interface SchemaViewerProps {
  /** A JSON Schema mapping (or boolean). Anything else renders as "No schema". */
  schema: unknown;
  /** Targets for `$ref` pointers left in the schema (the backend's `recursive_schemas`). */
  definitions?: Record<string, unknown> | undefined;
  /** Label of the root node. */
  rootName?: string;
  /** Nodes up to this depth start expanded. */
  defaultExpandDepth?: number;
}

function isRecord(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const TYPE_STYLES: Record<string, string> = {
  string: "text-emerald-400",
  integer: "text-sky-400",
  number: "text-sky-400",
  boolean: "text-amber-400",
  object: "text-violet-400",
  array: "text-pink-400",
  null: "text-zinc-500",
};
const NEUTRAL_TYPE = "text-zinc-400";

/** The declared type(s), inferred from structure when `type` is absent. */
function typeNames(schema: Json): string[] {
  const declared = schema.type;
  if (typeof declared === "string") return [declared];
  if (Array.isArray(declared)) {
    const names = declared.filter((t): t is string => typeof t === "string");
    if (names.length > 0) return names;
  }
  if (isRecord(schema.properties)) return ["object"];
  if (schema.items !== undefined) return ["array"];
  return [];
}

function describeConstraints(schema: Json): string[] {
  const out: string[] = [];
  if (typeof schema.format === "string") out.push(`format: ${schema.format}`);
  if (Array.isArray(schema.enum)) out.push(`enum: ${schema.enum.map((v) => JSON.stringify(v)).join(" | ")}`);
  if ("const" in schema) out.push(`const: ${JSON.stringify(schema.const)}`);
  if ("default" in schema) out.push(`default: ${JSON.stringify(schema.default)}`);
  for (const key of ["minimum", "maximum", "minLength", "maxLength", "pattern", "minItems", "maxItems"]) {
    if (schema[key] !== undefined) out.push(`${key}: ${String(schema[key])}`);
  }
  if (schema.nullable === true) out.push("nullable");
  if (schema.deprecated === true) out.push("deprecated");
  return out;
}

function TypeBadge({ label }: { label: string }) {
  return (
    <span data-testid="type-badge" className={cn("shrink-0 font-mono text-xs", TYPE_STYLES[label] ?? NEUTRAL_TYPE)}>
      {label}
    </span>
  );
}

interface NodeProps {
  name: string;
  schema: unknown;
  required: boolean;
  depth: number;
  /** `$ref` pointers on the path from the root; a repeat is a cycle. */
  refPath: readonly string[];
  definitions: Record<string, unknown>;
  expandDepth: number;
  /** Bumped by the toolbar: every node adopts `open` when `n` changes. */
  command: Command;
}

/** A child schema together with its label; the single place that decides what nests under a node. */
interface Child {
  key: string;
  name: string;
  schema: unknown;
  required: boolean;
}

function childrenOf(schema: Json): Child[] {
  const children: Child[] = [];
  if (isRecord(schema.properties)) {
    const required = new Set(Array.isArray(schema.required) ? schema.required : []);
    for (const [name, child] of Object.entries(schema.properties)) {
      children.push({ key: `p:${name}`, name, schema: child, required: required.has(name) });
    }
  }
  if (isRecord(schema.items) || typeof schema.items === "boolean") {
    children.push({ key: "items", name: "items", schema: schema.items, required: false });
  }
  if (isRecord(schema.additionalProperties)) {
    children.push({ key: "additional", name: "additionalProperties", schema: schema.additionalProperties, required: false });
  }
  for (const combinator of COMBINATORS) {
    const variants = schema[combinator];
    if (Array.isArray(variants)) {
      variants.forEach((variant, index) =>
        children.push({ key: `${combinator}:${index}`, name: `${combinator}[${index}]`, schema: variant, required: false }),
      );
    }
  }
  return children;
}

function SchemaNode({ name, schema, required, depth, refPath, definitions, expandDepth, command }: NodeProps) {
  const [open, setOpen] = useState(depth < expandDepth);
  const seen = useRef(command.n);
  useEffect(() => {
    if (command.n !== seen.current) {
      seen.current = command.n;
      setOpen(command.open);
    }
  }, [command]);

  const leaf = (badges: JSX.Element, extra?: JSX.Element) => (
    <div role="treeitem" aria-label={name}>
      {row(badges, extra)}
    </div>
  );
  const row = (badges: JSX.Element, extra?: JSX.Element, toggle?: JSX.Element) => (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-md px-1 py-1.5 hover:bg-zinc-800/40">
      {toggle ?? <span className="inline-block w-5 shrink-0" />}
      <span className="break-all font-mono text-sm font-medium text-foreground">{name}</span>
      {required && (
        <span data-testid="required-marker" title="Required" className="text-sm font-bold leading-none text-rose-400">
          *<span className="sr-only">required</span>
        </span>
      )}
      {badges}
      {extra}
    </div>
  );

  if (typeof schema === "boolean") {
    return leaf(<TypeBadge label={schema ? "any" : "never"} />);
  }
  if (!isRecord(schema)) {
    return leaf(<span className="text-xs text-muted">unsupported schema</span>);
  }

  // `$ref`: follow it into `definitions`, unless it is unknown or already on this path.
  const ref = typeof schema.$ref === "string" ? schema.$ref : null;
  if (ref !== null) {
    const target = definitions[ref];
    const label = ref.split("/").pop() || ref;
    if (refPath.includes(ref)) {
      return leaf(<TypeBadge label={`↻ ${label}`} />, <span className="text-xs text-muted">circular reference</span>);
    }
    if (target === undefined) {
      return leaf(<TypeBadge label={`$ref ${label}`} />, <span className="text-xs text-amber-300">unresolved reference</span>);
    }
    return (
      <SchemaNode
        name={name}
        schema={target}
        required={required}
        depth={depth}
        refPath={[...refPath, ref]}
        definitions={definitions}
        expandDepth={expandDepth}
        command={command}
      />
    );
  }

  const types = typeNames(schema);
  const children = depth >= MAX_DEPTH ? [] : childrenOf(schema);
  const constraints = describeConstraints(schema);
  const description = typeof schema.description === "string" ? schema.description : null;
  const itemType = isRecord(schema.items) ? typeNames(schema.items) : [];

  const badges = (
    <>
      {(types.length > 0 ? types : ["any"]).map((t) => (
        <TypeBadge key={t} label={t} />
      ))}
      {types.includes("array") && itemType.length > 0 && (
        <span className="text-xs text-muted">of {itemType.join(" | ")}</span>
      )}
    </>
  );
  const extra = (
    <>
      {constraints.map((c) => (
        <Badge key={c} variant="secondary" className="break-all font-mono text-[11px] font-normal">
          {c}
        </Badge>
      ))}
    </>
  );

  const toggle =
    children.length > 0 ? (
      <button
        type="button"
        aria-expanded={open}
        aria-label={`${open ? "Collapse" : "Expand"} ${name}`}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted hover:bg-zinc-700 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-glow"
      >
        <ChevronRight aria-hidden="true" className={cn("h-3.5 w-3.5 transition-transform", open && "rotate-90")} />
      </button>
    ) : undefined;

  return (
    <div role="treeitem" aria-expanded={children.length > 0 ? open : undefined} aria-label={name}>
      {row(badges, extra, toggle)}
      {description && <p className="ml-8 break-words pb-1 text-xs leading-relaxed text-muted">{description}</p>}
      {open && children.length > 0 && (
        <div role="group" className="ml-[0.65rem] border-l border-border/70 pl-3">
          {children.map((child) => (
            <SchemaNode
              key={child.key}
              name={child.name}
              schema={child.schema}
              required={child.required}
              depth={depth + 1}
              refPath={refPath}
              definitions={definitions}
              expandDepth={expandDepth}
        command={command}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/** Interactive, recursive tree view of a JSON Schema. Knows nothing about endpoints or filtering. */
export function SchemaViewer({ schema, definitions, rootName = "schema", defaultExpandDepth = 3 }: SchemaViewerProps) {
  const [command, setCommand] = useState<Command>({ n: 0, open: true });
  const [copied, setCopied] = useState(false);
  const [mode, setMode] = useState<"tree" | "json">("tree");
  const empty = schema === null || schema === undefined || (isRecord(schema) && Object.keys(schema).length === 0);
  if (empty) {
    return <p className="text-sm text-muted">No schema defined.</p>;
  }
  const copy = () => {
    void navigator.clipboard?.writeText(JSON.stringify(schema, null, 2)).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  };
  return (
    <div className="min-w-0 overflow-hidden rounded-lg border border-border bg-background/60">
      <div className="flex flex-wrap items-center justify-between gap-1 border-b border-border bg-surface/60 px-2 py-1">
        <div role="group" aria-label="Schema view" className="flex items-center rounded-md bg-zinc-800/60 p-0.5">
          {(["tree", "json"] as const).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={mode === m}
              onClick={() => setMode(m)}
              className={cn(
                "rounded px-2 py-0.5 text-xs font-medium capitalize transition-colors",
                mode === m ? "bg-background text-foreground shadow" : "text-muted hover:text-foreground",
              )}
            >
              {m === "json" ? "JSON" : "Tree"}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          {mode === "tree" && (
            <>
              <Button variant="ghost" size="sm" onClick={() => setCommand((c) => ({ n: c.n + 1, open: true }))}>
                <ChevronsUpDown className="h-3.5 w-3.5" aria-hidden="true" /> Expand all
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setCommand((c) => ({ n: c.n + 1, open: false }))}>
                <ChevronsDownUp className="h-3.5 w-3.5" aria-hidden="true" /> Collapse all
              </Button>
            </>
          )}
          <Button variant="ghost" size="sm" onClick={copy} aria-label="Copy schema as JSON">
            {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
            {copied ? "Copied" : "Copy"}
          </Button>
        </div>
      </div>
      {mode === "json" && <JsonView value={schema} />}
      <div role="tree" aria-label={`${rootName} schema`} hidden={mode !== "tree"} className="min-w-0 overflow-x-auto p-2">
        <SchemaNode
          name={rootName}
          schema={schema}
          required={false}
          depth={0}
          refPath={[]}
          definitions={definitions ?? {}}
          expandDepth={defaultExpandDepth}
          command={command}
        />
      </div>
    </div>
  );
}

export default SchemaViewer;
