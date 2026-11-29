export const UNKNOWN = "UNKNOWN";
export const GATO_MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump";
export const ENTRY_PAIR_WARNING = "UNSUPPORTED_ENTRY_PAIR_PROVENANCE";

export function displayValue(value: string | number | boolean | null | undefined): string {
  if (value === null || value === undefined) return UNKNOWN;
  if (typeof value === "string" && value.trim() === "") return UNKNOWN;
  if (typeof value === "number" && !Number.isFinite(value)) return UNKNOWN;
  return String(value);
}

export function displayUsd(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return UNKNOWN;
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return UNKNOWN;
  const abs = Math.abs(n);
  const digits = abs === 0 ? 2 : abs >= 1 ? 4 : abs >= 0.01 ? 6 : 8;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: digits,
  }).format(n);
}

export function displayPrice(value: string | number | null | undefined): string {
  return displayUsd(value);
}

export function displayPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return UNKNOWN;
  return `${(value * 100).toFixed(0)}%`;
}

export function shortMint(mint: string | null | undefined, size = 4): string {
  if (!mint) return UNKNOWN;
  if (mint.length <= size * 2 + 3) return mint;
  return `${mint.slice(0, size)}…${mint.slice(-size)}`;
}

export function formatDurationMinutes(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined || !Number.isFinite(minutes) || minutes < 0) return UNKNOWN;
  const whole = Math.floor(minutes);
  const days = Math.floor(whole / 1440);
  const hours = Math.floor((whole % 1440) / 60);
  const mins = whole % 60;
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${mins}m`;
  return `${mins}m`;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return UNKNOWN;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return UNKNOWN;
  return date.toLocaleString();
}

export function identityStatusLabel(payload: { configured: boolean; status: string } | null | undefined): string {
  if (!payload) return UNKNOWN;
  if (!payload.configured) return "IDENTITY_NOT_CONFIGURED";
  return displayValue(payload.status);
}

export function hasGatoEntryWarning(position: {
  mint_address: string;
  entry_pair_warning: string | null;
}): boolean {
  return position.mint_address === GATO_MINT || position.entry_pair_warning === ENTRY_PAIR_WARNING;
}

export function signedUsd(value: string | number | null | undefined): { text: string; tone: string } {
  if (value === null || value === undefined || value === "") {
    return { text: UNKNOWN, tone: "text-zinc-500" };
  }
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return { text: UNKNOWN, tone: "text-zinc-500" };
  const text = displayUsd(n);
  if (n > 0) return { text: `+${text.replace("$", "$")}`, tone: "text-emerald-400" };
  if (n < 0) return { text, tone: "text-rose-400" };
  return { text, tone: "text-zinc-300" };
}
