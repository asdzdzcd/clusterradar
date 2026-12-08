
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { useEffect } from "react";

export function cn(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(" ");
}

export function formatCurrency(value: number, compact = true): string {
  if (!Number.isFinite(value)) return "$0";
  if (compact && Math.abs(value) >= 1_000_000_000) return `$${(value / 1_000_000_000).toFixed(2)}B`;
  if (compact && Math.abs(value) >= 1_000_000) return `$${(value / 1_000_000).toFixed(2)}M`;
  if (compact && Math.abs(value) >= 10_000) return `$${(value / 1_000).toFixed(1)}K`;
  return `$${value.toLocaleString("en-US", { maximumFractionDigits: value < 100 ? 2 : 0 })}`;
}

export function formatNumber(value: number): string {
  return value.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

export function formatDate(value: string | null, includeYear = false): string {
  if (!value) return "—";
  const date = new Date(value.length === 10 ? `${value}T00:00:00Z` : value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    ...(includeYear ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

export function formatDateTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: "UTC",
  });
}

export function timeAgo(value: string | null): string {
  if (!value) return "Never";
  const elapsed = Date.now() - new Date(value).getTime();
  const minutes = Math.max(0, Math.floor(elapsed / 60_000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return formatDate(value);
}

export function transactionLabel(code: string): string {
  const labels: Record<string, string> = {
    P: "Open-market buy",
    S: "Open-market sale",
    A: "Grant / award",
    M: "Option exercise",
    F: "Tax withholding",
    G: "Gift",
    X: "Option exercise",
  };
  return labels[code] ?? `Code ${code}`;
}

// Muted, distinct marks for issuer tickers (no purple/cyan/neon).
const TICKER_COLORS = [
  "bg-accent-600",
  "bg-emerald-700",
  "bg-sky-800",
  "bg-slate-700",
  "bg-rose-700",
  "bg-amber-700",
  "bg-stone-600",
  "bg-accent-800",
];

export function TickerMark({ ticker, size = "md" }: { ticker: string; size?: "sm" | "md" | "lg" }) {
  const color = TICKER_COLORS[[...ticker].reduce((sum, char) => sum + char.charCodeAt(0), 0) % TICKER_COLORS.length];
  const dimensions = size === "lg" ? "h-12 w-12 text-sm" : size === "sm" ? "h-8 w-8 text-[10px]" : "h-10 w-10 text-xs";
  return (
    <div className={cn("grid shrink-0 place-items-center rounded-xl font-bold tracking-tight text-white", color, dimensions)}>
      {/* Demo tickers (DEMOA…DEMOD) would all read "DEMO"; show the letter that tells them apart. */}
      {/^DEMO.$/.test(ticker) ? ticker.slice(4) : ticker.slice(0, 4)}
    </div>
  );
}

export function ScoreRing({ score, size = 54 }: { score: number; size?: number }) {
  const radius = (size - 8) / 2;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference - (score / 100) * circumference;
  const color = score >= 75 ? "#059669" : score >= 55 ? "#2f5089" : "#d97706";

  return (
    <div className="relative shrink-0" style={{ width: size, height: size }} aria-label={`Signal score ${score}`}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={radius} fill="none" stroke="#e8edf3" strokeWidth="4" />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth="4"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
        />
      </svg>
      <div className="absolute inset-0 grid place-items-center">
        <span className="text-sm font-bold text-slate-900">{score}</span>
      </div>
    </div>
  );
}

export function Badge({
  children,
  tone = "slate",
  className,
}: {
  children: ReactNode;
  tone?: "slate" | "green" | "accent" | "amber" | "rose" | "sky" | "dark";
  className?: string;
}) {
  const tones = {
    slate: "border-slate-200 bg-slate-50 text-slate-600",
    green: "border-emerald-200 bg-emerald-50 text-emerald-700",
    accent: "border-accent-200 bg-accent-50 text-accent-700",
    amber: "border-amber-200 bg-amber-50 text-amber-800",
    rose: "border-rose-200 bg-rose-50 text-rose-700",
    sky: "border-sky-200 bg-sky-50 text-sky-700",
    dark: "border-slate-700 bg-slate-800 text-slate-200",
  };
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold",
        tones[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function Modal({
  open,
  onClose,
  children,
  maxWidth = "max-w-4xl",
}: {
  open: boolean;
  onClose: () => void;
  children: ReactNode;
  maxWidth?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handler);
    return () => {
      document.body.style.overflow = previous;
      window.removeEventListener("keydown", handler);
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-950/55 p-4 backdrop-blur-sm sm:p-8">
      <button type="button" aria-label="Close dialog" className="fixed inset-0 cursor-default" onClick={onClose} />
      <div className={cn("relative z-10 my-auto w-full rounded-2xl bg-white shadow-2xl", maxWidth)}>
        {children}
      </div>
    </div>
  );
}

export function ModalCloseButton({ onClose }: { onClose: () => void }) {
  return (
    <button
      type="button"
      onClick={onClose}
      className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700"
      aria-label="Close"
    >
      <X className="h-4 w-4" />
    </button>
  );
}