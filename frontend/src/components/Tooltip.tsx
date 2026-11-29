import type { ReactNode } from "react";

export function Hint({ text, children }: { text: string; children: ReactNode }) {
  return (
    <span className="group relative inline-flex cursor-help border-b border-dotted border-zinc-500" title={text}>
      {children}
      <span className="pointer-events-none absolute left-0 top-full z-30 mt-1 hidden w-64 rounded-lg border border-white/10 bg-ink-800 p-2 text-xs font-normal text-zinc-300 shadow-xl group-hover:block">
        {text}
      </span>
    </span>
  );
}
