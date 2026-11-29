import type { ReactNode } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { ApiError } from "../lib/api";
import { UNKNOWN } from "../lib/format";

export function PageHeader({
  title,
  subtitle,
  kicker,
}: {
  title: string;
  subtitle?: string;
  kicker?: string;
}) {
  return (
    <div className="mb-6 border-b border-white/5 pb-4">
      {kicker ? (
        <p className="mb-1 text-[11px] font-medium uppercase tracking-[0.18em] text-emerald-400/80">{kicker}</p>
      ) : null}
      <h1 className="text-2xl font-semibold tracking-tight text-zinc-50">{title}</h1>
      {subtitle ? <p className="mt-1 max-w-3xl text-sm leading-relaxed text-zinc-400">{subtitle}</p> : null}
    </div>
  );
}

export function Card({
  children,
  className = "",
  title,
  eyebrow,
}: {
  children: ReactNode;
  className?: string;
  title?: string;
  eyebrow?: string;
}) {
  return (
    <section
      className={`rounded-xl border border-white/[0.08] bg-ink-900/70 p-4 shadow-[0_0_0_1px_rgba(16,185,129,0.04),0_12px_40px_rgba(0,0,0,0.35)] backdrop-blur-sm ${className}`}
    >
      {eyebrow ? (
        <p className="mb-1 text-[11px] font-medium text-zinc-400">{eyebrow}</p>
      ) : null}
      {title ? <h2 className="mb-3 text-sm font-semibold tracking-tight text-zinc-100">{title}</h2> : null}
      {children}
    </section>
  );
}

export function StatCard({
  label,
  value,
  hint,
  tone,
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: string;
}) {
  const unknown = value === UNKNOWN;
  return (
    <Card>
      <p className="text-xs text-zinc-300">{label}</p>
      <p className={`mt-2 break-words font-mono text-xl ${tone ?? (unknown ? "text-zinc-400" : "text-zinc-50")}`}>{value}</p>
      {hint ? <p className="mt-1 break-words text-xs text-zinc-300">{hint}</p> : null}
    </Card>
  );
}

export function Badge({
  children,
  tone = "zinc",
}: {
  children: ReactNode;
  tone?: "zinc" | "emerald" | "amber" | "rose" | "sky";
}) {
  const colors: Record<string, string> = {
    zinc: "border-white/10 bg-zinc-800/80 text-zinc-300",
    emerald: "border-emerald-500/20 bg-emerald-950/80 text-emerald-300",
    amber: "border-amber-500/20 bg-amber-950/80 text-amber-200",
    rose: "border-rose-500/20 bg-rose-950/80 text-rose-300",
    sky: "border-sky-500/20 bg-sky-950/80 text-sky-300",
  };
  return (
    <span
      className={`inline-flex items-center rounded-md border px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wide ${colors[tone]}`}
    >
      {children}
    </span>
  );
}

export function ProvenanceBadge({ kind }: { kind: "provider" | "ingest" | "mock" | "historical" | "unavailable" | "catalog" }) {
  const map = {
    provider: { tone: "emerald" as const, label: "PROVIDER_TIMESTAMPED" },
    ingest: { tone: "amber" as const, label: "INGEST_CLOCK_ONLY" },
    mock: { tone: "zinc" as const, label: "MOCK / ISOLATED RESEARCH" },
    historical: { tone: "sky" as const, label: "HISTORICAL RESEARCH" },
    unavailable: { tone: "rose" as const, label: "UNAVAILABLE" },
    catalog: { tone: "zinc" as const, label: "PRODUCTION CATALOG" },
  };
  const item = map[kind];
  return <Badge tone={item.tone}>{item.label}</Badge>;
}

export function SkeletonRows() {
  return (
    <div className="space-y-2">
      <div className="h-8 animate-pulse rounded bg-white/10" />
      <div className="h-8 animate-pulse rounded bg-white/10" />
      <div className="h-8 animate-pulse rounded bg-white/5" />
    </div>
  );
}

export function QueryState({
  isLoading,
  error,
  empty,
  emptyMessage = "No stored observations for this view.",
  children,
}: {
  isLoading: boolean;
  error: unknown;
  empty?: boolean;
  emptyMessage?: string;
  children: ReactNode;
}) {
  if (isLoading) {
    return (
      <Card>
        <div className="mb-2 flex items-center gap-2 text-[11px] uppercase tracking-wide text-zinc-500">
          <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
          Loading stored backend data…
        </div>
        <SkeletonRows />
      </Card>
    );
  }
  if (error) {
    const unavailable = error instanceof TypeError || (error instanceof ApiError && error.status >= 500);
    const message = error instanceof ApiError ? error.message : "API unavailable";
    return (
      <Card className="flex items-start gap-3 text-amber-200">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          <p className="font-medium">{unavailable ? "API unavailable" : "Request failed"}</p>
          <p className="mt-1 text-sm text-zinc-400">{message}. No values were invented to fill this view.</p>
        </div>
      </Card>
    );
  }
  if (empty) {
    return (
      <Card>
        <p className="text-sm text-zinc-400">{emptyMessage}</p>
      </Card>
    );
  }
  return <>{children}</>;
}

export function Table({
  headers,
  children,
  onSort,
  sortKey,
  sortDir,
}: {
  headers: { key: string; label: ReactNode; sortable?: boolean }[] | string[];
  children: ReactNode;
  onSort?: (key: string) => void;
  sortKey?: string;
  sortDir?: "asc" | "desc";
}) {
  const cols = headers.map((header) => (typeof header === "string" ? { key: header, label: header } : header));
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-left text-sm">
        <thead>
          <tr className="border-b border-white/10 text-xs text-zinc-300">
            {cols.map((header) => (
              <th key={header.key} className="px-3 py-2 font-medium">
                {header.sortable && onSort ? (
                  <button type="button" className="hover:text-zinc-200" onClick={() => onSort(header.key)}>
                    {header.label}
                    {sortKey === header.key ? (sortDir === "asc" ? " ↑" : " ↓") : ""}
                  </button>
                ) : (
                  header.label
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-white/5">{children}</tbody>
      </table>
    </div>
  );
}
