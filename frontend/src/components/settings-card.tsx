import { Bell, CalendarClock, Check, LoaderCircle, Mail, Save, Send, SlidersHorizontal } from "lucide-react";
import { useState } from "react";
import type { DashboardSettings } from "../lib/types";
import { Badge, cn } from "./shared";

const fieldClass =
  "mt-1.5 w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-sm font-semibold text-white outline-none focus:border-accent-300 focus:ring-2 focus:ring-accent-400/40";

export function SettingsCard({
  settings,
  onSave,
  onTestAlert,
}: {
  settings: DashboardSettings;
  onSave: (next: DashboardSettings) => Promise<void>;
  onTestAlert: () => Promise<{ status: string; channel: string } | null>;
}) {
  const [draft, setDraft] = useState(settings);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string | null>(null);

  const dirty = (Object.keys(settings) as (keyof DashboardSettings)[]).some((key) => draft[key] !== settings[key]);

  async function save() {
    setSaving(true);
    try {
      await onSave(draft);
    } finally {
      setSaving(false);
    }
  }

  async function testAlert() {
    setTesting(true);
    setTestResult(null);
    try {
      const result = await onTestAlert();
      setTestResult(result ? `${result.channel}: ${result.status}` : "Failed");
    } finally {
      setTesting(false);
    }
  }

  return (
    <section className="overflow-hidden rounded-2xl bg-[#101828] text-white shadow-sm">
      <div className="border-b border-white/10 p-5">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 text-accent-300" aria-hidden />
            <h2 className="text-sm font-semibold">Rule engine</h2>
          </div>
          <Badge tone="dark">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
            Monitoring
          </Badge>
        </div>
        <p className="mt-4 text-2xl font-semibold tracking-tight">
          {settings.minInsiders}+ insiders
          <span className="text-slate-500"> / </span>
          {settings.windowDays} days
        </p>
        <p className="mt-1 text-xs leading-5 text-slate-400">
          Distinct insiders making open-market purchases of their own company&apos;s stock in the same window.
        </p>
        <div className="mt-3 flex flex-wrap gap-1.5">
          <Badge tone="dark">Code P</Badge>
          <Badge tone="dark">Common stock</Badge>
          <Badge tone="dark">Min ${settings.minTransactionValue.toLocaleString("en-US")}</Badge>
          {settings.excludePlannedTrades ? <Badge tone="dark">No 10b5-1 plans</Badge> : null}
        </div>
      </div>

      <div className="space-y-4 p-5">
        <div className="grid grid-cols-2 gap-3">
          <label className="text-xs font-medium text-slate-400">
            Distinct insiders
            <input
              type="number"
              min={2}
              max={10}
              value={draft.minInsiders}
              onChange={(event) => setDraft({ ...draft, minInsiders: Number(event.target.value) })}
              className={fieldClass}
            />
          </label>
          <label className="text-xs font-medium text-slate-400">
            Window (days)
            <input
              type="number"
              min={2}
              max={60}
              value={draft.windowDays}
              onChange={(event) => setDraft({ ...draft, windowDays: Number(event.target.value) })}
              className={fieldClass}
            />
          </label>
        </div>

        <label className="block text-xs font-medium text-slate-400">
          Minimum purchase value (USD)
          <input
            type="number"
            min={0}
            step={1000}
            value={draft.minTransactionValue}
            onChange={(event) => setDraft({ ...draft, minTransactionValue: Number(event.target.value) })}
            className={fieldClass}
          />
        </label>

        <label className="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-white/10 bg-white/5 px-3 py-2.5">
          <span className="text-xs text-slate-300">
            <span className="flex items-center gap-2 font-medium">
              <CalendarClock className="h-3.5 w-3.5" aria-hidden />
              Ignore pre-planned trades
            </span>
            <span className="mt-0.5 block text-[11px] leading-4 text-slate-400">
              Rule 10b5-1 plan purchases were scheduled in advance, so they say less about insiders&apos; current view.
            </span>
          </span>
          <input
            type="checkbox"
            checked={draft.excludePlannedTrades}
            onChange={(event) => setDraft({ ...draft, excludePlannedTrades: event.target.checked })}
            className="mt-0.5 h-4 w-4 shrink-0 accent-emerald-500"
          />
        </label>

        <label className="block text-xs font-medium text-slate-400">
          Alert email (subscribed to the SNS topic)
          <div className="relative mt-1.5">
            <Mail className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" aria-hidden />
            <input
              type="email"
              value={draft.alertEmail ?? ""}
              placeholder="analyst@company.com"
              onChange={(event) => setDraft({ ...draft, alertEmail: event.target.value.trim() || null })}
              className={cn(fieldClass, "mt-0 pl-9 font-normal placeholder:text-slate-500")}
            />
          </div>
        </label>

        <label className="flex cursor-pointer items-center justify-between rounded-lg border border-white/10 bg-white/5 px-3 py-2.5">
          <span className="flex items-center gap-2 text-xs font-medium text-slate-300">
            <Bell className="h-3.5 w-3.5" aria-hidden />
            Create alerts for new clusters
          </span>
          <input
            type="checkbox"
            checked={draft.alertsEnabled}
            onChange={(event) => setDraft({ ...draft, alertsEnabled: event.target.checked })}
            className="h-4 w-4 accent-emerald-500"
          />
        </label>

        <div className="flex gap-2 pt-1">
          <button
            type="button"
            onClick={() => void save()}
            disabled={!dirty || saving}
            className={cn(
              "inline-flex flex-1 items-center justify-center gap-2 rounded-lg px-3 py-2.5 text-xs font-semibold transition",
              dirty ? "bg-accent-500 text-white hover:bg-accent-400" : "cursor-not-allowed bg-white/5 text-slate-400",
            )}
          >
            {saving ? (
              <LoaderCircle className="h-3.5 w-3.5 animate-spin" aria-hidden />
            ) : dirty ? (
              <Save className="h-3.5 w-3.5" aria-hidden />
            ) : (
              <Check className="h-3.5 w-3.5" aria-hidden />
            )}
            {saving ? "Re-running…" : dirty ? "Save & re-run" : "Rules saved"}
          </button>
          <button
            type="button"
            onClick={() => void testAlert()}
            disabled={testing}
            className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-3 py-2.5 text-xs font-semibold text-slate-200 transition hover:bg-white/10 disabled:opacity-50"
          >
            {testing ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Send className="h-3.5 w-3.5" aria-hidden />}
            Test
          </button>
        </div>
        {testResult ? (
          <p className="text-center text-[11px] text-emerald-300" role="status">
            Last test · {testResult}
          </p>
        ) : null}
      </div>
    </section>
  );
}
