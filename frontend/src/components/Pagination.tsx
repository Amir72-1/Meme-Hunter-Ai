export function Pagination({
  page,
  pageSize,
  total,
  onPage,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const current = Math.min(page, pages);
  const start = total === 0 ? 0 : (current - 1) * pageSize + 1;
  const end = Math.min(total, current * pageSize);

  return (
    <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-400">
      <p>
        {start}–{end} of {total}
      </p>
      <div className="flex gap-2">
        <button
          type="button"
          disabled={current <= 1}
          onClick={() => onPage(current - 1)}
          className="rounded border border-white/10 px-3 py-1 disabled:opacity-40"
        >
          Previous
        </button>
        <span className="px-2 py-1">
          Page {current} / {pages}
        </span>
        <button
          type="button"
          disabled={current >= pages}
          onClick={() => onPage(current + 1)}
          className="rounded border border-white/10 px-3 py-1 disabled:opacity-40"
        >
          Next
        </button>
      </div>
    </div>
  );
}
