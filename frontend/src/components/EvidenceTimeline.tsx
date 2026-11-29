import { buildEvidenceTimeline, type TimelineEvent } from "../lib/timeline";
import { formatTime } from "../lib/format";
import { Badge } from "./ui";

export function EvidenceTimeline(props: Parameters<typeof buildEvidenceTimeline>[0]) {
  const events = buildEvidenceTimeline(props);
  if (events.length === 0) {
    return <p className="text-sm text-zinc-400">No stored evidence events for this mint.</p>;
  }
  return (
    <ol className="space-y-3">
      {events.map((event, index) => (
        <TimelineItem key={`${event.kind}-${event.at}-${index}`} event={event} />
      ))}
    </ol>
  );
}

function TimelineItem({ event }: { event: TimelineEvent }) {
  return (
    <li className="border-l border-white/10 pl-4">
      <p className="text-xs text-zinc-500">{formatTime(new Date(event.at).toISOString())}</p>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
        <Badge>{event.kind}</Badge>
        <span className="font-mono text-xs text-zinc-300">{event.status}</span>
      </div>
      <p className="mt-1 text-xs text-zinc-400">
        source {event.source} · {event.freshness}
        {event.reject ? ` · reject ${event.reject}` : ""}
      </p>
    </li>
  );
}
