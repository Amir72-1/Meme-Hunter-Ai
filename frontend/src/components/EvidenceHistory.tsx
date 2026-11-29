import { evidenceExecutableDisplay, evidenceFreshnessLabel } from "../lib/enrichment";
import { displayValue, formatTime, shortMint } from "../lib/format";
import type { CombinedEvidenceRecord } from "../lib/types";
import { Badge, Table } from "./ui";

export function EvidenceHistory({ rows }: { rows: CombinedEvidenceRecord[] }) {
  if (rows.length === 0) {
    return <p className="text-sm text-zinc-400">No combined evidence rows in storage. Status MISSING.</p>;
  }
  return (
    <div className="overflow-x-auto">
      <Table
        headers={[
          "Source",
          "Observed",
          "Ingested",
          "Pool",
          "Trade tx",
          "Reserve slot",
          "Validation",
          "Reject",
          "Freshness",
          "Executable",
        ]}
      >
        {rows.map((row) => (
          <tr key={row.id}>
            <td className="px-3 py-2 text-xs">{displayValue(row.evidence_source)}</td>
            <td className="px-3 py-2 text-xs">{formatTime(row.price_observed_at)}</td>
            <td className="px-3 py-2 text-xs">{formatTime(row.ingested_at)}</td>
            <td className="px-3 py-2 font-mono text-xs">{shortMint(row.pool_address, 4)}</td>
            <td className="px-3 py-2 font-mono text-xs">{shortMint(row.tx_signature, 4)}</td>
            <td className="px-3 py-2 font-mono text-xs">{displayValue(row.reserve_snapshot_slot)}</td>
            <td className="px-3 py-2">
              <Badge>{displayValue(row.stored_status)}</Badge>
            </td>
            <td className="px-3 py-2 text-xs">{displayValue(row.reject_reason)}</td>
            <td className="px-3 py-2 text-xs">{evidenceFreshnessLabel(row)}</td>
            <td className="px-3 py-2 font-mono text-xs">{String(evidenceExecutableDisplay(row))}</td>
          </tr>
        ))}
      </Table>
    </div>
  );
}
