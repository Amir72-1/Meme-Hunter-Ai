import { displayPrice, displayValue, ENTRY_PAIR_WARNING, formatTime, GATO_MINT, shortMint } from "../lib/format";
import type { PaperOrder, PaperOrderInspect } from "../lib/types";
import { Badge } from "./ui";

function fromListOrder(order: PaperOrder): PaperOrderInspect {
  const assumptions = (order.assumptions ?? null) as Record<string, unknown> | null;
  const pool =
    (typeof assumptions?.quote_pair_address === "string" && assumptions.quote_pair_address) ||
    (typeof assumptions?.pair_address === "string" && assumptions.pair_address) ||
    null;
  const warning =
    order.mint_address === GATO_MINT && pool
      ? ENTRY_PAIR_WARNING
      : null;
  return {
    id: order.id,
    client_order_id: order.client_order_id,
    mint_address: order.mint_address,
    side: order.side,
    status: order.status,
    recorded_entry_price: order.observed_price_usd,
    simulated_price_usd: order.simulated_price_usd,
    source_quote: typeof assumptions?.observed_price_field === "string" ? assumptions.observed_price_field : null,
    pool_address: pool,
    tracked_pool: null,
    slippage_bps: order.slippage_bps ?? null,
    fee_bps: order.fee_bps ?? null,
    fee_usd: order.fee_usd ?? null,
    slippage_usd: order.slippage_usd ?? null,
    quantity: order.fill_quantity,
    cost_basis: order.fill_notional_usd,
    paper_quote_id: null,
    entry_pair_warning: warning,
    assumptions,
    notes: [],
    created_at: order.created_at,
    filled_at: order.filled_at,
    rewritten: false,
  };
}

export function PaperOrderAssumptions({
  order,
  trackedPool,
}: {
  order: PaperOrderInspect | PaperOrder;
  trackedPool?: string | null;
}) {
  const inspect: PaperOrderInspect = "recorded_entry_price" in order ? order : fromListOrder(order);
  const warning = inspect.entry_pair_warning;
  const isGato = inspect.mint_address === GATO_MINT;
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap gap-2">
        <Badge>{inspect.side}</Badge>
        <Badge tone="zinc">{inspect.status}</Badge>
        {warning ? <Badge tone="amber">{warning}</Badge> : null}
      </div>
      <dl className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4 font-mono text-xs">
        <div>
          <dt className="text-zinc-500">Recorded entry price</dt>
          <dd>{displayPrice(inspect.recorded_entry_price)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Source quote</dt>
          <dd>{displayValue(inspect.source_quote)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Pool address</dt>
          <dd>{shortMint(inspect.pool_address, 6)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Tracked pool</dt>
          <dd>{shortMint(inspect.tracked_pool ?? trackedPool, 6)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Slippage bps</dt>
          <dd>{displayValue(inspect.slippage_bps)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Trading fee bps</dt>
          <dd>{displayValue(inspect.fee_bps)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Quantity</dt>
          <dd>{displayValue(inspect.quantity)}</dd>
        </div>
        <div>
          <dt className="text-zinc-500">Cost basis</dt>
          <dd>{displayPrice(inspect.cost_basis)}</dd>
        </div>
      </dl>
      {warning || isGato ? (
        <p className="rounded-lg border border-amber-500/40 bg-amber-950/50 p-3 text-amber-50">
          {isGato
            ? "GATO historical entry quote came from a different pool than the verified tracked PumpSwap pool. Recorded fill is not rewritten. Unsupported historical returns are not verified strategy performance."
            : "Entry-pair warning: recorded quote pool does not match the tracked pool. Not rewritten."}
        </p>
      ) : null}
      <p className="text-xs text-zinc-500">
        Simulated at {formatTime(inspect.filled_at ?? inspect.created_at)}. Hypothetical paper fill. Not a blockchain
        transaction.
      </p>
    </div>
  );
}
