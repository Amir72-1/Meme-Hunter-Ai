import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { CopyButton } from "../components/CopyButton";
import { PaperOrderAssumptions } from "../components/PaperOrderAssumptions";
import { Hint } from "../components/Tooltip";
import { Badge, Card, PageHeader, QueryState, StatCard } from "../components/ui";
import { useVisibleTokenIntel } from "../hooks/useVisibleTokenIntel";
import { api } from "../lib/api";
import { identityView } from "../lib/enrichment";
import {
  displayPrice,
  displayUsd,
  displayValue,
  ENTRY_PAIR_WARNING,
  formatTime,
  GATO_MINT,
  hasGatoEntryWarning,
  shortMint,
  signedUsd,
} from "../lib/format";
import type { PaperOrder, PaperPortfolio, PaperPosition } from "../lib/types";

type OrderList = { items: PaperOrder[]; note?: string };

export function EntryWarning({ position }: { position: PaperPosition }) {
  if (!hasGatoEntryWarning(position) && !position.entry_pair_warning) return null;
  const code = position.entry_pair_warning || ENTRY_PAIR_WARNING;
  return (
    <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-950/50 p-3 text-sm text-amber-100">
      <p className="font-mono font-semibold">{code}</p>
      {(position.mint_address === GATO_MINT || code === ENTRY_PAIR_WARNING) && (
        <p className="mt-1 text-amber-50/90">
          GATO historical BUY used a different pool from the verified tracked PumpSwap pool. Entry pair{" "}
          <span className="font-mono">{shortMint(position.entry_pair_address, 6)}</span> vs tracked{" "}
          <span className="font-mono">{shortMint(position.tracked_pair_address, 6)}</span>. Current mark and unrealized
          P&amp;L stay UNKNOWN unless a valid quote exists for the locked pair. This dashboard does not invent a
          position value.
        </p>
      )}
    </div>
  );
}

export function PortfolioPage() {
  const portfolio = useQuery({ queryKey: ["paper-portfolio"], queryFn: () => api.paperPortfolio() as Promise<PaperPortfolio> });
  const orders = useQuery({ queryKey: ["paper-orders"], queryFn: () => api.paperOrders() as Promise<OrderList> });
  const book = portfolio.data;
  const realized = signedUsd(book?.realized_pnl_usd);
  const unrealized =
    book?.valuation_status === "UNKNOWN" || book?.unrealized_pnl_usd == null
      ? { text: "UNKNOWN", tone: "text-zinc-500" }
      : signedUsd(book.unrealized_pnl_usd);
  const open = (book?.positions ?? []).filter((p) => Number(p.quantity) !== 0);
  const intel = useVisibleTokenIntel(
    open.map((p) => p.mint_address),
    ["identity", "quote"],
    open.length > 0,
  );

  return (
    <div>
      <PageHeader
        kicker="Simulated book"
        title="Paper Portfolio"
        subtitle="Simulated book only. Ledger values are historical paper records. Unsupported marks stay UNKNOWN and are not verified strategy returns. No BUY or SELL controls."
      />
      <QueryState isLoading={portfolio.isLoading} error={portfolio.error}>
        {book?.book_status === "NOT_INITIALIZED" || book?.valuation_status === "NOT_INITIALIZED" ? (
          <p className="mb-3 rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-sm text-amber-100">
            Paper book is NOT_INITIALIZED. This GET did not create a portfolio.
          </p>
        ) : null}
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Starting paper balance" value={displayUsd(book?.starting_cash_usd)} />
          <StatCard label="Available cash" value={displayUsd(book?.cash_available_usd)} />
          <StatCard label="Open positions" value={displayValue(open.length)} />
          <StatCard
            label="Position cost basis"
            value={displayUsd(
              open.reduce((sum, position) => {
                const n = Number(position.cost_basis_usd);
                return Number.isFinite(n) ? sum + n : sum;
              }, 0),
            )}
          />
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          <StatCard label="Valuation" value={displayValue(book?.valuation_status)} />
          <StatCard label="Realized P&L" value={realized.text} tone={realized.tone} />
          <StatCard
            label="Unrealized P&L"
            value={unrealized.text}
            tone={unrealized.tone}
            hint="Valid quote evidence only. GATO unsupported entry pair is not treated as a strategy return."
          />
        </div>
        {book?.note ? <p className="mt-2 text-xs text-zinc-300">{book.note}</p> : null}
      </QueryState>

      <Card className="mt-4" title="Performance" eyebrow="No invented equity series">
        <p className="text-sm text-zinc-200">
          No performance chart is drawn. Valid equity observations are not sufficient, and the GATO mark remains UNKNOWN. An empty chart is the honest state.
        </p>
      </Card>

      <Card className="mt-4">
        <h2 className="mb-3 text-sm font-semibold">Open positions</h2>
        <QueryState
          isLoading={portfolio.isLoading}
          error={portfolio.error}
          empty={open.length === 0}
          emptyMessage="No open paper positions."
        >
          {open.map((position) => {
            const reliableMark =
              position.valuation_status !== "UNKNOWN" && position.mark_price_usd != null;
            const upnl =
              position.valuation_status === "UNKNOWN" || position.unrealized_pnl_usd == null
                ? { text: "UNKNOWN", tone: "text-zinc-500" }
                : signedUsd(position.unrealized_pnl_usd);
            const bundle = intel.data?.[position.mint_address];
            const ident = identityView(bundle?.identity);
            const quoteFresh = bundle?.quote
              ? bundle.quote.status === "FRESH" || bundle.quote.executable
                ? "quote stored"
                : displayValue(bundle.quote.status)
              : "MISSING";
            return (
              <div key={position.id} className="mb-4 rounded-lg border border-white/10 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1">
                    <Link className="font-mono text-emerald-300 hover:underline" to={`/tokens/${position.mint_address}`}>
                      {shortMint(position.mint_address, 6)}
                    </Link>
                    <CopyButton value={position.mint_address} label="Copy mint" />
                  </span>
                  <Badge>{position.valuation_status}</Badge>
                </div>
                <div className="mt-2 grid gap-2 text-sm sm:grid-cols-2 lg:grid-cols-3">
                  <p>Qty {displayValue(position.quantity)}</p>
                  <p>Entry {displayPrice(position.average_cost_usd)}</p>
                  <p>Cost basis {displayUsd(position.cost_basis_usd)}</p>
                  <p>Mark {reliableMark ? displayPrice(position.mark_price_usd) : "UNKNOWN"}</p>
                  <p className={upnl.tone}>
                    Unrealized {upnl.text}{" "}
                    <Hint text="Unrealized P&L is shown only when a valid quote exists for the locked pair.">?</Hint>
                  </p>
                  <p>
                    Quote {quoteFresh} · identity {ident.label}
                  </p>
                </div>
                <EntryWarning position={position} />
              </div>
            );
          })}
        </QueryState>
      </Card>

      <Card className="mt-4">
        <h2 className="mb-3 text-sm font-semibold">Historical orders</h2>
        <QueryState
          isLoading={orders.isLoading}
          error={orders.error}
          empty={(orders.data?.items.length ?? 0) === 0}
          emptyMessage="No paper orders in storage."
        >
          <div className="space-y-4">
            {(orders.data?.items ?? []).map((order) => (
              <details key={order.id} className="rounded-lg border border-white/10 p-3">
                <summary className="cursor-pointer text-sm">
                  {formatTime(order.created_at)} · {order.side} · {shortMint(order.mint_address)} · {order.status} ·{" "}
                  {displayPrice(order.simulated_price_usd ?? order.observed_price_usd)}
                </summary>
                <div className="mt-3">
                  <PaperOrderAssumptions order={order} />
                </div>
              </details>
            ))}
          </div>
        </QueryState>
      </Card>
    </div>
  );
}
