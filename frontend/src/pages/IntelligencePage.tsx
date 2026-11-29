import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { displayValue, formatTime } from "../lib/format";
import { Card, PageHeader, QueryState, StatCard, Table } from "../components/ui";

type NewsList = { items: { id: number; title: string; source: string; url: string; published_at: string | null; category: string | null }[]; total: number };
type NarrativeList = {
  items: { id: number; name: string; category: string | null; trend_score: number; mention_count: number | null; description: string | null }[];
  total: number;
};
type IntelligenceStatus = { news: Record<string, unknown>; social: Record<string, unknown>; narratives: Record<string, unknown>; note: string };
type MarketMonitorStatus = { last_status: string; last_scan_at: string | null; last_tokens_scanned: number | null; note: string };

export function IntelligencePage() {
  const status = useQuery({ queryKey: ["intel-status"], queryFn: () => api.intelligenceStatus() as Promise<IntelligenceStatus> });
  const news = useQuery({ queryKey: ["news"], queryFn: () => api.news() as Promise<NewsList> });
  const narratives = useQuery({ queryKey: ["narratives"], queryFn: () => api.narratives() as Promise<NarrativeList> });
  const monitor = useQuery({ queryKey: ["market-monitor"], queryFn: () => api.marketMonitorStatus() as Promise<MarketMonitorStatus> });

  return (
    <div>
      <PageHeader
        kicker="Stored feeds"
        title="Market Intelligence"
        subtitle="Historical catalog news and narratives. Stage 47 narrative monitoring is prepared and is not collecting. No viral trend is invented."
      />
      <QueryState isLoading={status.isLoading || monitor.isLoading} error={status.error || monitor.error}>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="News last status" value={displayValue(status.data?.news?.last_scan_status as string | undefined)} />
          <StatCard label="Narratives last status" value={displayValue(status.data?.narratives?.last_scan_status as string | undefined)} />
          <StatCard label="Social last status" value={displayValue(status.data?.social?.last_scan_status as string | undefined)} />
          <StatCard label="Market monitor" value={displayValue(monitor.data?.last_status)} hint={formatTime(monitor.data?.last_scan_at)} />
        </div>
        {status.data?.note ? <p className="mt-2 text-xs text-zinc-300">{status.data.note}</p> : null}
      </QueryState>
      <Card className="mt-4" title="Stage 47 narrative monitoring" eyebrow="Prepared, not collecting">
        <p className="text-sm text-zinc-200">
          Continuous narrative monitoring is prepared and is not activated. Existing RSS feeds remain the source contract. Reddit, X, and Telegram are NOT_CONFIGURED. No viral trend is fabricated.
        </p>
      </Card>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card>
          <h2 className="mb-3 text-sm font-semibold">Historical narratives</h2>
          <p className="mb-2 text-xs text-zinc-300">Stored catalog rows can be stale. Trend score is not a live viral measurement. Discovery time and token corroboration are UNKNOWN until Stage 47 collection is authorized.</p>
          <QueryState
            isLoading={narratives.isLoading}
            error={narratives.error}
            empty={(narratives.data?.items.length ?? 0) === 0}
            emptyMessage="No stored narratives."
          >
            <Table headers={["Name", "Trend", "Mentions", "Category"]}>
              {(narratives.data?.items ?? []).map((item) => (
                <tr key={item.id}>
                  <td className="px-3 py-2">{item.name}</td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.trend_score)}</td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.mention_count)}</td>
                  <td className="px-3 py-2">{displayValue(item.category)}</td>
                </tr>
              ))}
            </Table>
          </QueryState>
        </Card>
        <Card>
          <h2 className="mb-3 text-sm font-semibold">Historical news</h2>
          <p className="mb-2 text-xs text-zinc-300">Source and publication time come from the stored catalog. Discovery time, freshness, corroboration, and token relevance stay UNKNOWN when the row does not include them.</p>
          <QueryState
            isLoading={news.isLoading}
            error={news.error}
            empty={(news.data?.items.length ?? 0) === 0}
            emptyMessage="No stored news items."
          >
            <Table headers={["Title", "Source", "Published", "Discovered", "Freshness", "Corroboration", "Token relevance"]}>
              {(news.data?.items ?? []).map((item) => (
                <tr key={item.id}>
                  <td className="px-3 py-2">
                    <a className="text-emerald-300 hover:underline" href={item.url} target="_blank" rel="noreferrer">
                      {item.title}
                    </a>
                  </td>
                  <td className="px-3 py-2">{item.source}</td>
                  <td className="px-3 py-2 text-xs">{formatTime(item.published_at)}</td>
                  <td className="px-3 py-2">UNKNOWN</td>
                  <td className="px-3 py-2">historical</td>
                  <td className="px-3 py-2">UNKNOWN</td>
                  <td className="px-3 py-2">UNKNOWN</td>
                </tr>
              ))}
            </Table>
          </QueryState>
        </Card>
      </div>
    </div>
  );
}
