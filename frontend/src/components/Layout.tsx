import { Suspense, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  Brain,
  Cpu,
  LayoutDashboard,
  Menu,
  Radar,
  ShieldAlert,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";
import { ChunkErrorBoundary } from "./ChunkErrorBoundary";
import { api } from "../lib/api";
import type { PaperStatus } from "../lib/types";

const nav = [
  { to: "/", label: "Overview", icon: LayoutDashboard },
  { to: "/tokens", label: "Token Explorer", icon: Radar },
  { to: "/opportunities", label: "AI Opportunity Hunter", icon: Brain },
  { to: "/security", label: "Security Scanner", icon: ShieldAlert },
  { to: "/portfolio", label: "Paper Portfolio", icon: Wallet },
  { to: "/intelligence", label: "Market Intelligence", icon: Activity },
  { to: "/smart-trader", label: "Smart Trader Intelligence", icon: Sparkles },
  { to: "/system", label: "System Status", icon: Cpu },
];

export function Layout() {
  const [open, setOpen] = useState(false);
  const status = useQuery({
    queryKey: ["paper-status"],
    queryFn: () => api.paperStatus() as Promise<PaperStatus>,
    staleTime: 120_000,
    refetchOnReconnect: false,
  });
  const autoTrading = status.data?.auto_trading === true;
  const live = status.data?.live_trading === true;

  return (
    <div className="min-h-screen overflow-x-hidden lg:grid lg:grid-cols-[240px_minmax(0,1fr)] xl:grid-cols-[272px_minmax(0,1fr)]">
      <header className="sticky top-0 z-20 flex items-center justify-between border-b border-white/10 bg-[#07090d]/90 px-4 py-3 backdrop-blur lg:hidden">
        <div>
          <p className="text-[10px] uppercase tracking-[0.2em] text-emerald-400/80">Paper terminal</p>
          <p className="text-sm font-semibold">MEME HUNTER AI</p>
        </div>
        <button type="button" aria-label="Toggle navigation" onClick={() => setOpen((v) => !v)}>
          {open ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </header>

      <aside
        className={`${open ? "block" : "hidden"} border-b border-white/10 bg-[#080a0e] lg:block lg:min-h-screen lg:border-b-0 lg:border-r lg:border-white/[0.06]`}
      >
        <div className="hidden px-5 py-6 lg:block">
          <p className="text-[10px] font-medium uppercase tracking-[0.22em] text-emerald-400/70">Solana · paper only</p>
          <p className="mt-1 text-base font-semibold tracking-tight">MEME HUNTER AI</p>
          <p className="mt-1 text-xs leading-relaxed text-zinc-500">Read-only intelligence terminal. No live wallet. No order tickets.</p>
        </div>
        <nav className="flex flex-col gap-0.5 p-3">
          {nav.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === "/"}
                onClick={() => setOpen(false)}
                className={({ isActive }) =>
                  `flex min-h-11 items-center justify-between gap-2 rounded-lg px-3 py-2 text-[13px] ${
                    isActive
                      ? "bg-emerald-500/10 text-emerald-200 ring-1 ring-emerald-500/25"
                      : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
                  }`
                }
              >
                <span className="flex items-center gap-2">
                  <Icon className="h-4 w-4 shrink-0 opacity-80" />
                  {item.label}
                </span>
                {"soon" in item && item.soon ? (
                  <span className="rounded border border-amber-500/30 bg-amber-950/60 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-amber-200">
                    Coming soon
                  </span>
                ) : null}
              </NavLink>
            );
          })}
        </nav>
      </aside>

      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-emerald-500/15 bg-gradient-to-r from-emerald-950/50 to-transparent px-4 py-2 text-[11px] text-zinc-300">
          <span className="rounded border border-amber-400/30 bg-amber-500/15 px-2 py-0.5 font-semibold tracking-wide text-amber-100">
            PAPER_ONLY
          </span>
          <span>trading_authorized=false</span>
          <span>executable_quote=false</span>
          <span>Automatic trading {autoTrading ? "ON" : "OFF"}</span>
          <span>Live trading {live ? "ON" : "OFF"}</span>
          <span className="text-zinc-500">No wallet · no private keys · GET-only</span>
        </div>
        <main className="min-w-0 max-w-full overflow-x-hidden px-3 py-6 sm:px-4 lg:px-8">
          <Suspense fallback={<p className="text-sm text-zinc-400">Loading workspace…</p>}>
            <ChunkErrorBoundary>
              <Outlet />
            </ChunkErrorBoundary>
          </Suspense>
        </main>
      </div>
    </div>
  );
}
