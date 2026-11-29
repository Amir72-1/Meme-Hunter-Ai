import { FormEvent, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { CopyButton } from "../components/CopyButton";
import { Pagination } from "../components/Pagination";
import { Hint } from "../components/Tooltip";
import { Badge, Card, PageHeader, ProvenanceBadge, QueryState, Table } from "../components/ui";
import { api } from "../lib/api";
import { displayPrice, displayUsd, displayValue, formatTime, shortMint } from "../lib/format";
import type { TokenIntelligence, TokenIntelligenceList } from "../lib/types";

export const TOKEN_PAGE_SIZE = 20;

const SORT_MAP: Record<string, string> = {
  symbol: "symbol",
  price: "price_usd",
  liquidity: "liquidity_usd",
  security: "security_score",
  opportunity: "opportunity_score",
  freshness: "snapshot_age_seconds",
  updated: "snapshot_at",
};

function opportunityBadge(item: TokenIntelligence) {
  if (!item.opportunity_status) return { label: "UNSCORED", tone: "zinc" as const, current: false };
  if (item.opportunity_status !== "SCORED") {
    return { label: item.opportunity_status, tone: "zinc" as const, current: false };
  }
  if (item.opportunity_stale) {
    return { label: `${item.opportunity_classification || "SCORED"} (STALE)`, tone: "amber" as const, current: false };
  }
  return {
    label: item.opportunity_classification || "SCORED",
    tone: item.opportunity_classification === "HIGH_OPPORTUNITY" ? ("emerald" as const) : ("sky" as const),
    current: item.opportunity_classification === "HIGH_OPPORTUNITY",
  };
}

export function TokensPage() {
  const queryClient = useQueryClient();
  const [q, setQ] = useState("");
  const [search, setSearch] = useState("");
  const [minLiquidity, setMinLiquidity] = useState("");
  const [page, setPage] = useState(1);
  const [sortKey, setSortKey] = useState("updated");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  const tokens = useQuery({
    queryKey: ["token-intelligence", search, minLiquidity, page, sortKey, sortDir],
    queryFn: () =>
      api.tokenIntelligence({
        limit: TOKEN_PAGE_SIZE,
        offset: (page - 1) * TOKEN_PAGE_SIZE,
        q: search || undefined,
        min_liquidity: minLiquidity ? Number(minLiquidity) : undefined,
        sort: SORT_MAP[sortKey] || "last_discovered_at",
        order: sortDir,
      }) as Promise<TokenIntelligenceList>,
  });

  useEffect(() => {
    for (const item of tokens.data?.items ?? []) {
      queryClient.setQueryData(["token-intelligence-row", item.token_address], item);
    }
  }, [tokens.data, queryClient]);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setPage(1);
    setSearch(q.trim());
  }

  function onSort(key: string) {
    if (sortKey === key) setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(key);
      setSortDir(key === "symbol" ? "asc" : "desc");
    }
    setPage(1);
  }

  const headers = [
    { key: "symbol", label: "Token", sortable: true },
    { key: "mint", label: "Mint" },
    { key: "pool", label: "Tracked pool" },
    { key: "price", label: "Price", sortable: true },
    { key: "liquidity", label: "Liquidity", sortable: true },
    { key: "mcap", label: "Market cap" },
    {
      key: "security",
      label: <Hint text="Stored security classification. Missing data is not safe.">Security</Hint>,
      sortable: true,
    },
    {
      key: "opportunity",
      label: (
        <Hint text="SCORED only. Stale stored scores are labeled STALE and are not current signals.">Opportunity</Hint>
      ),
      sortable: true,
    },
    { key: "freshness", label: "Freshness", sortable: true },
    { key: "provenance", label: "Provenance" },
    { key: "identity", label: "Pair identity" },
    { key: "updated", label: "Last updated", sortable: true },
  ];

  const items = tokens.data?.items ?? [];

  return (
    <div>
      <PageHeader
        kicker="Research table"
        title="Token Explorer"
        subtitle="Unified stored intelligence from GET /api/v1/tokens/intelligence. Catalog snapshots use ingest/scan clocks unless a provider timestamp is present on the quote. Stale scores are not live signals."
      />
      <form onSubmit={onSubmit} className="mb-4 flex flex-wrap gap-2">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search name, symbol, or mint"
          aria-label="Search name, symbol, or mint"
          className="w-full min-w-[220px] flex-1 rounded-lg border border-white/10 bg-ink-800 px-3 py-2 text-sm outline-none focus:border-emerald-500/50"
        />
        <input
          value={minLiquidity}
          onChange={(e) => setMinLiquidity(e.target.value)}
          placeholder="Min liquidity USD"
          aria-label="Min liquidity USD"
          className="w-40 rounded-lg border border-white/10 bg-ink-800 px-3 py-2 text-sm outline-none"
        />
        <button type="submit" className="rounded-lg bg-emerald-700 px-4 py-2 text-sm font-medium text-white">
          Filter
        </button>
      </form>
      <Card>
        <QueryState
          isLoading={tokens.isLoading}
          error={tokens.error}
          empty={!tokens.isLoading && items.length === 0}
          emptyMessage="No tokens match these filters in storage."
        >
          <p className="mb-3 text-xs text-zinc-500">{tokens.data?.total ?? 0} stored tokens · sort applies to the full filtered set</p>
          <Table headers={headers} onSort={onSort} sortKey={sortKey} sortDir={sortDir}>
            {items.map((item) => {
              const opp = opportunityBadge(item);
              return (
                <tr key={item.token_address} className="hover:bg-white/5">
                  <td className="px-3 py-2">
                    <Link className="text-emerald-300 hover:underline" to={`/tokens/${item.token_address}`}>
                      {displayValue(item.name)}{" "}
                      <span className="text-zinc-500">({displayValue(item.symbol)})</span>
                    </Link>
                  </td>
                  <td className="px-3 py-2">
                    <span className="inline-flex items-center gap-1 font-mono text-xs">
                      {shortMint(item.token_address)}
                      <CopyButton value={item.token_address} label="Copy mint" />
                    </span>
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">{shortMint(item.tracked_pool)}</td>
                  <td className="px-3 py-2 font-mono">{displayPrice(item.price_usd)}</td>
                  <td className="px-3 py-2 font-mono">{displayUsd(item.liquidity_usd)}</td>
                  <td className="px-3 py-2 font-mono">{displayUsd(item.market_cap)}</td>
                  <td className="px-3 py-2">
                    <Badge tone={item.security_status ? "amber" : "zinc"}>
                      {item.security_status ? displayValue(item.security_band || item.security_status) : "UNASSESSED"}
                    </Badge>
                    <div className="mt-1 font-mono text-[11px] text-zinc-500">
                      score {displayValue(item.security_score)} · conf {displayValue(item.security_confidence)}
                    </div>
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={opp.tone}>{opp.label}</Badge>
                    <div className="mt-1 font-mono text-[11px] text-zinc-500">
                      score {opp.current || (item.opportunity_status === "SCORED" && !item.opportunity_stale) ? displayValue(item.opportunity_score) : "UNKNOWN"}
                    </div>
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={item.snapshot_freshness === "FRESH" ? "emerald" : "amber"}>{item.snapshot_freshness}</Badge>
                  </td>
                  <td className="px-3 py-2">
                    <ProvenanceBadge kind="catalog" />
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={item.identity_status === "VERIFIED" ? "sky" : "amber"}>
                      {item.identity_status === "VERIFIED" ? "HISTORICAL_VERIFIED" : item.identity_status}
                    </Badge>
                  </td>
                  <td className="px-3 py-2 text-xs">{formatTime(item.latest_snapshot_at)}</td>
                </tr>
              );
            })}
          </Table>
          <Pagination page={page} pageSize={TOKEN_PAGE_SIZE} total={tokens.data?.total ?? 0} onPage={setPage} />
        </QueryState>
      </Card>
    </div>
  );
}
