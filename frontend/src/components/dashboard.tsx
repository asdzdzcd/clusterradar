
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bell,
  Check,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Database,
  ExternalLink,
  FileText,
  FlaskConical,
  Layers3,
  LoaderCircle,
  LogOut,
  Menu,
  Radar,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  TrendingUp,
  Users,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { api } from "../lib/api";
import type { AlertView, DashboardData, DashboardSettings } from "../lib/types";
import { ClusterDetail } from "./cluster-detail";
import { SettingsCard } from "./settings-card";
import { Badge, cn, formatCurrency, formatDate, formatNumber, TickerMark, timeAgo, transactionLabel } from "./shared";
import { SyncDialog } from "./sync-dialog";

const NAV_ITEMS = [
  { href: "#overview", label: "Overview", icon: Activity },
  { href: "#clusters", label: "Cluster signals", icon: Layers3 },
  { href: "#activity", label: "Transactions", icon: TrendingUp },
  { href: "#filings", label: "Form 4 filings", icon: FileText },
  { href: "#alerts", label: "Alerts", icon: Bell },
];

function StatCard({
  label,
  value,
  detail,
  icon: Icon,
  accent = false,
}: {
  label: string;
  value: string;
  detail: string;
  icon: typeof Activity;
  accent?: boolean;
}) {
  return (
    <article
      className={cn(
        "relative overflow-hidden rounded-2xl border bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]",
        accent ? "border-emerald-200" : "border-slate-200",
      )}
    >
      {accent ? <div className="absolute inset-x-0 top-0 h-0.5 bg-emerald-500" /> : null}
      <div className="flex items-start justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.1em] text-slate-400">{label}</p>
          <p className="mt-2 text-3xl font-semibold tracking-tight text-slate-950">{value}</p>
        </div>
        <div className={cn("grid h-10 w-10 place-items-center rounded-xl", accent ? "bg-emerald-50 text-emerald-600" : "bg-slate-100 text-slate-500")}>
          <Icon className="h-5 w-5" />
        </div>
      </div>
      <p className="mt-3 text-xs text-slate-500">{detail}</p>
    </article>
  );
}

function SectionHeading({ title, subtitle, action }: { title: string; subtitle?: string; action?: React.ReactNode }) {
  return (
    <div className="flex items-end justify-between gap-4">
      <div>
        <h2 className="text-lg font-semibold tracking-tight text-slate-950">{title}</h2>
        {subtitle ? <p className="mt-1 text-xs text-slate-500">{subtitle}</p> : null}
      </div>
      {action}
    </div>
  );
}

export function RadarDashboard({
  initialData,
  userEmail,
  onSignOut,
}: {
  initialData: DashboardData;
  userEmail: string | null;
  onSignOut: (() => void) | null;
}) {
  const [data, setData] = useState(initialData);
  const [syncOpen, setSyncOpen] = useState(false);
  const [selectedClusterId, setSelectedClusterId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("active");
  const [mobileNav, setMobileNav] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [toast, setToast] = useState<{ message: string; tone: "success" | "error" } | null>(null);

  function notify(message: string, tone: "success" | "error" = "success") {
    setToast({ message, tone });
    window.setTimeout(() => setToast(null), 4500);
  }

  async function refresh() {
    setRefreshing(true);
    try {
      setData(await api<DashboardData>(`/api/dashboard?days=${data.settings.lookbackDays > 90 ? 180 : 90}`));
    } catch (caught) {
      notify(caught instanceof Error ? caught.message : "Refresh failed.", "error");
    } finally {
      setRefreshing(false);
    }
  }

  async function clearDemo() {
    if (!window.confirm("Remove the demo companies? Live EDGAR records and their alerts are kept.")) return;
    try {
      await api("/api/demo", { method: "DELETE" });
      await refresh();
      notify("Demo data removed. Live EDGAR records were preserved.");
    } catch (caught) {
      notify(caught instanceof Error ? caught.message : "Could not clear demo data.", "error");
    }
  }

  async function loadDemo() {
    try {
      await api("/api/demo", { method: "POST" });
      await refresh();
      notify("Demo dataset loaded and rules re-evaluated.");
    } catch (caught) {
      notify(caught instanceof Error ? caught.message : "Could not load demo data.", "error");
    }
  }

  async function saveSettings(next: DashboardSettings) {
    try {
      const { alertEmail, ...rules } = next;
      const payload = await api<{ detection: { clustersDetected: number }; message: string | null }>("/api/settings", {
        method: "PUT",
        body: alertEmail ? { ...rules, alertEmail } : { ...rules, clearAlertEmail: true },
      });
      await refresh();
      notify(payload.message ?? `Rules updated · ${payload.detection.clustersDetected} clusters detected.`);
    } catch (caught) {
      notify(caught instanceof Error ? caught.message : "Could not save settings.", "error");
    }
  }

  async function sendTestAlert(): Promise<{ status: string; channel: string } | null> {
    try {
      const payload = await api<AlertView>("/api/alerts/test", { method: "POST" });
      await refresh();
      notify(`Test alert created · ${payload.channel}: ${payload.status}`);
      return { status: payload.status, channel: payload.channel };
    } catch (caught) {
      notify(caught instanceof Error ? caught.message : "Test alert failed.", "error");
      return null;
    }
  }

  const visibleClusters = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return data.clusters.filter((cluster) => {
      if (statusFilter !== "all" && cluster.status !== statusFilter) return false;
      if (!normalized) return true;
      return (
        cluster.ticker.toLowerCase().includes(normalized) ||
        cluster.companyName.toLowerCase().includes(normalized) ||
        cluster.members.some((member) => member.name.toLowerCase().includes(normalized))
      );
    });
  }, [data.clusters, query, statusFilter]);

  const lastRun = data.runs[0] ?? null;
  const latestAlert = data.alerts[0] ?? null;

  return (
    <div className="min-h-screen bg-[#f5f7fb] text-slate-900">
      {mobileNav ? (
        <button
          type="button"
          aria-label="Close navigation"
          className="fixed inset-0 z-40 bg-slate-950/50 lg:hidden"
          onClick={() => setMobileNav(false)}
        />
      ) : null}

      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-50 flex w-64 flex-col bg-[#0c1424] text-slate-300 transition-transform lg:translate-x-0",
          mobileNav ? "translate-x-0" : "-translate-x-full",
        )}
      >
        <div className="flex h-[72px] items-center gap-3 border-b border-white/[0.07] px-5">
          <div className="grid h-9 w-9 place-items-center rounded-xl bg-emerald-500 text-slate-950 shadow-[0_0_24px_rgba(16,185,129,0.28)]">
            <Radar className="h-5 w-5" strokeWidth={2.4} />
          </div>
          <div>
            <p className="text-sm font-semibold tracking-tight text-white">ClusterRadar</p>
            <p className="text-[10px] uppercase tracking-[0.16em] text-slate-500">Insider intelligence</p>
          </div>
          <button
            type="button"
            className="ml-auto text-slate-500 lg:hidden"
            onClick={() => setMobileNav(false)}
            aria-label="Close navigation"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="px-4 py-5">
          <p className="px-3 text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-600">Surveillance</p>
          <nav className="mt-2 space-y-1">
            {NAV_ITEMS.map((item, index) => (
              <a
                key={item.href}
                href={item.href}
                onClick={() => setMobileNav(false)}
                className={cn(
                  "flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition",
                  index === 0
                    ? "bg-white/[0.07] text-white"
                    : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
                )}
              >
                <item.icon className="h-4 w-4" />
                {item.label}
                {item.label === "Cluster signals" && data.stats.activeClusters > 0 ? (
                  <span className="ml-auto rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold text-emerald-400">
                    {data.stats.activeClusters}
                  </span>
                ) : null}
              </a>
            ))}
          </nav>
        </div>

        <div className="mx-4 rounded-2xl border border-white/[0.07] bg-white/[0.03] p-4">
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            Production architecture
          </div>
          <div className="mt-4 space-y-3">
            {[
              ["EventBridge", "Runs every 30 minutes"],
              ["Lambda (Python)", "Reads EDGAR's daily index"],
              ["RDS PostgreSQL", "Filings, trades, clusters"],
              ["SNS", "Email alerts"],
            ].map(([name, detail]) => (
              <div key={name} className="flex items-center gap-3">
                <div className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                <div>
                  <p className="text-xs font-medium text-slate-300">{name}</p>
                  <p className="text-[10px] text-slate-600">{detail}</p>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="mt-auto border-t border-white/[0.07] p-4">
          <div className="flex items-center gap-3 rounded-xl px-2 py-2">
            <div className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-accent-600 text-xs font-bold uppercase text-white" aria-hidden>
              {(userEmail ?? "an").slice(0, 2)}
            </div>
            <div className="min-w-0">
              <p className="truncate text-xs font-medium text-slate-200">{userEmail ?? "Analyst"}</p>
              <p className="truncate text-[10px] text-slate-500">{onSignOut ? "Signed in with Cognito" : "Local development, no sign-in"}</p>
            </div>
            {onSignOut ? (
              <button
                type="button"
                onClick={onSignOut}
                className="ml-auto grid h-8 w-8 shrink-0 place-items-center rounded-lg text-slate-400 transition hover:bg-white/5 hover:text-white"
                aria-label="Sign out"
                title="Sign out"
              >
                <LogOut className="h-4 w-4" />
              </button>
            ) : null}
          </div>
        </div>
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-30 flex h-[72px] items-center border-b border-slate-200 bg-white/90 px-5 backdrop-blur sm:px-8">
          <button
            type="button"
            onClick={() => setMobileNav(true)}
            className="mr-3 grid h-9 w-9 place-items-center rounded-lg border border-slate-200 text-slate-600 lg:hidden"
            aria-label="Open navigation"
          >
            <Menu className="h-4 w-4" />
          </button>
          <div>
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <span>Workspace</span>
              <ChevronRight className="h-3 w-3" />
              <span className="font-medium text-slate-600">Insider intelligence</span>
            </div>
            <p className="mt-0.5 hidden text-[11px] text-slate-400 sm:block">
              Last sync {lastRun ? timeAgo(lastRun.finishedAt ?? lastRun.startedAt) : "not yet run"}
            </p>
          </div>

          <div className="ml-auto flex items-center gap-2">
            <div className="hidden items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px] font-medium text-slate-600 md:flex">
              <span className={cn("h-1.5 w-1.5 rounded-full", data.hasLiveData ? "bg-emerald-500" : "bg-amber-500")} />
              {data.hasLiveData ? "EDGAR connected" : "Demo environment"}
            </div>
            <button
              type="button"
              onClick={() => void refresh()}
              disabled={refreshing}
              className="grid h-9 w-9 place-items-center rounded-xl border border-slate-200 bg-white text-slate-500 transition hover:bg-slate-50 hover:text-slate-800 disabled:opacity-50"
              aria-label="Refresh dashboard"
              title="Refresh dashboard"
            >
              <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
            </button>
            <button
              type="button"
              onClick={() => setSyncOpen(true)}
              className="inline-flex items-center gap-2 rounded-xl bg-slate-950 px-4 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">Sync EDGAR</span>
              <span className="sm:hidden">Sync</span>
            </button>
          </div>
        </header>

        <main id="overview" className="mx-auto max-w-[1500px] px-5 py-7 sm:px-8 sm:py-9">
          <section className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-emerald-600">
                <span className="relative flex h-2 w-2">
                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />
                  <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
                </span>
                Surveillance active · Form 4
              </div>
              <h1 className="mt-2 text-3xl font-semibold tracking-tight text-slate-950 sm:text-[2.15rem]">
                Insider cluster-buy radar
              </h1>
              <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-500">
                Detect coordinated open-market buying across reporting owners, backed by the original SEC filings and a transparent rules engine.
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2 text-xs text-slate-400">
              <Clock3 className="h-3.5 w-3.5" />
              {formatDate(new Date().toISOString())} · {data.settings.lookbackDays}-day lookback
            </div>
          </section>

          {data.hasDemoData ? (
            <section className="mt-6 flex flex-col gap-3 rounded-2xl border border-amber-200 bg-amber-50 px-5 py-4 sm:flex-row sm:items-center">
              <FlaskConical className="h-5 w-5 shrink-0 text-amber-700" />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold text-amber-950">
                  {data.hasLiveData ? "Live EDGAR data is mixed with demo companies" : "You're viewing demo data"}
                </p>
                <p className="mt-0.5 text-xs leading-5 text-amber-800">
                  The demo uses four made-up companies marked "(demo)", with no links to SEC documents.{" "}
                  {data.hasLiveData
                    ? "Clearing it removes only those companies; live filings and alerts stay."
                    : "Sync EDGAR to load real Form 4 filings."}
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <button
                  type="button"
                  onClick={() => void loadDemo()}
                  className="rounded-lg border border-amber-300 bg-white/70 px-3 py-2 text-xs font-semibold text-amber-900 hover:bg-white"
                >
                  Reset demo
                </button>
                <button
                  type="button"
                  onClick={() => void clearDemo()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-amber-900 px-3 py-2 text-xs font-semibold text-white hover:bg-amber-950"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Clear demo
                </button>
              </div>
            </section>
          ) : data.hasLiveData ? (
            <section className="mt-6 flex items-center gap-3 rounded-2xl border border-emerald-200 bg-emerald-50 px-5 py-3.5">
              <CheckCircle2 className="h-5 w-5 text-emerald-600" />
              <p className="text-sm text-emerald-900">
                <span className="font-semibold">Live EDGAR mode.</span> Dashboard records are sourced from SEC ownership filings.
              </p>
            </section>
          ) : null}

          <section className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="Active clusters"
              value={String(data.stats.activeClusters)}
              detail={`${data.stats.newClusters7d} first detected in the last 7 days`}
              icon={Layers3}
              accent
            />
            <StatCard
              label="Insiders buying"
              value={String(data.stats.insidersBuying30d)}
              detail="Distinct reporting owners · last 30 days"
              icon={Users}
            />
            <StatCard
              label="Open-market volume"
              value={formatCurrency(data.stats.purchaseVolume30d)}
              detail={`${formatNumber(data.stats.purchaseCount30d)} purchase transactions · 30 days`}
              icon={TrendingUp}
            />
            <StatCard
              label="Form 4 filings"
              value={formatNumber(data.stats.filingsProcessed)}
              detail={`${data.stats.trackedCompanies} issuers in the surveillance universe`}
              icon={FileText}
            />
          </section>

          <div className="mt-8 grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_350px]">
            <section id="clusters" className="scroll-mt-24">
              <SectionHeading
                title="Detected clusters"
                subtitle={`${visibleClusters.length} buying episode${visibleClusters.length === 1 ? "" : "s"} in the current view`}
                action={
                  <div className="flex items-center gap-2">
                    <div className="relative hidden sm:block">
                      <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
                      <input
                        value={query}
                        onChange={(event) => setQuery(event.target.value)}
                        placeholder="Search ticker or insider"
                        aria-label="Search clusters by ticker, company or insider"
                        className="w-48 rounded-xl border border-slate-200 bg-white py-2 pl-9 pr-3 text-xs outline-none transition focus:border-accent-400 focus:ring-4 focus:ring-accent-100"
                      />
                    </div>
                    <select
                      value={statusFilter}
                      onChange={(event) => setStatusFilter(event.target.value)}
                      className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-600 outline-none focus:border-accent-400"
                      aria-label="Filter clusters by status"
                    >
                      <option value="active">Active</option>
                      <option value="dismissed">Dismissed</option>
                      <option value="all">All statuses</option>
                    </select>
                  </div>
                }
              />

              <div className="mt-4 space-y-3">
                {visibleClusters.length === 0 ? (
                  <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-10 text-center">
                    <Layers3 className="mx-auto h-8 w-8 text-slate-300" />
                    <h3 className="mt-3 font-semibold text-slate-800">No clusters in this view</h3>
                    <p className="mx-auto mt-1 max-w-md text-sm leading-6 text-slate-500">
                      {data.stats.filingsProcessed === 0
                        ? "Sync SEC EDGAR or load the demo dataset to start detecting buying clusters."
                        : "No buying episodes match the current filters. Try all statuses or relax the rule in the engine panel."}
                    </p>
                    {data.stats.filingsProcessed === 0 ? (
                      <div className="mt-4 flex justify-center gap-2">
                        <button
                          type="button"
                          onClick={() => setSyncOpen(true)}
                          className="rounded-xl bg-slate-950 px-4 py-2 text-xs font-semibold text-white"
                        >
                          Sync EDGAR
                        </button>
                        <button
                          type="button"
                          onClick={() => void loadDemo()}
                          className="rounded-xl border border-slate-300 px-4 py-2 text-xs font-semibold text-slate-700"
                        >
                          Load demo
                        </button>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  visibleClusters.map((cluster) => (
                    <article
                      key={cluster.id}
                      className={cn(
                        "group overflow-hidden rounded-2xl border bg-white shadow-[0_1px_2px_rgba(16,24,40,0.03)] transition hover:border-accent-200 hover:shadow-[0_12px_36px_rgba(16,24,40,0.07)]",
                        cluster.status === "dismissed" ? "border-slate-200 opacity-70" : "border-slate-200",
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => setSelectedClusterId(cluster.id)}
                        className="block w-full p-5 text-left"
                      >
                        <div className="flex items-start gap-4">
                          <TickerMark ticker={cluster.ticker} size="lg" />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <h3 className="text-base font-semibold text-slate-950">{cluster.ticker}</h3>
                              <span className="truncate text-sm text-slate-500">{cluster.companyName}</span>
                              {cluster.isDemo ? <Badge tone="amber">Demo</Badge> : <Badge tone="green">SEC</Badge>}
                              {cluster.status === "dismissed" ? <Badge tone="rose">Dismissed</Badge> : null}
                            </div>
                            <p className="mt-1.5 text-xs text-slate-500">
                              {cluster.insiderCount} insiders · {formatDate(cluster.windowStart)}–{formatDate(cluster.windowEnd)}
                              <span className="mx-1.5 text-slate-300">·</span>
                              {cluster.transactionCount} open-market purchases
                            </p>
                            <div className="mt-3 flex items-center">
                              <div className="flex -space-x-2">
                                {cluster.members.slice(0, 4).map((member) => (
                                  <div
                                    key={member.id}
                                    title={`${member.name} · ${member.officerTitle ?? "Reporting owner"}`}
                                    className="grid h-7 w-7 place-items-center rounded-full border-2 border-white bg-slate-100 text-[9px] font-bold text-slate-600"
                                  >
                                    {member.name
                                      .split(" ")
                                      .map((part) => part[0])
                                      .slice(0, 2)
                                      .join("")}
                                  </div>
                                ))}
                                {cluster.members.length > 4 ? (
                                  <div className="grid h-7 w-7 place-items-center rounded-full border-2 border-white bg-slate-200 text-[9px] font-bold text-slate-600">
                                    +{cluster.members.length - 4}
                                  </div>
                                ) : null}
                              </div>
                              <p className="ml-3 truncate text-[11px] text-slate-400">
                                {cluster.members
                                  .slice(0, 2)
                                  .map((member) => member.officerTitle || member.name)
                                  .join(" · ")}
                                {cluster.members.length > 2 ? ` +${cluster.members.length - 2}` : ""}
                              </p>
                            </div>
                          </div>
                          <div className="flex shrink-0 flex-col items-end gap-2">
                            <div className="flex items-center gap-2">
                              <div className="text-right">
                                <p className="text-[9px] uppercase tracking-wide text-slate-400">Signal</p>
                                <p className="text-sm font-bold text-slate-800">{cluster.score}</p>
                              </div>
                              <div
                                className={cn(
                                  "grid h-10 w-10 place-items-center rounded-full border-[3px] text-[10px] font-bold",
                                  cluster.score >= 75
                                    ? "border-emerald-500 text-emerald-700"
                                    : cluster.score >= 55
                                      ? "border-accent-500 text-accent-700"
                                      : "border-amber-500 text-amber-700",
                                )}
                              >
                                {cluster.score >= 75 ? "HIGH" : cluster.score >= 55 ? "MED" : "LOW"}
                              </div>
                            </div>
                            <p className="text-lg font-semibold tracking-tight text-slate-950">
                              {formatCurrency(cluster.totalValue)}
                            </p>
                          </div>
                        </div>
                        <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-3">
                          <div className="flex items-center gap-2 text-[11px] text-slate-400">
                            <ShieldCheck className="h-3.5 w-3.5 text-emerald-500" />
                            Rule verified · {cluster.insiderCount} distinct CIKs
                            {cluster.alertedAt ? (
                              <>
                                <span className="text-slate-300">·</span>
                                <Bell className="h-3 w-3" />
                                Alerted {timeAgo(cluster.alertedAt)}
                              </>
                            ) : null}
                          </div>
                          <span className="inline-flex items-center gap-1 text-xs font-semibold text-accent-600 group-hover:text-accent-800">
                            View evidence
                            <ArrowRight className="h-3.5 w-3.5 transition group-hover:translate-x-0.5" />
                          </span>
                        </div>
                      </button>
                    </article>
                  ))
                )}
              </div>
            </section>

            <aside className="space-y-5">
              <SettingsCard
                key={JSON.stringify(data.settings)}
                settings={data.settings}
                onSave={saveSettings}
                onTestAlert={sendTestAlert}
              />

              <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <Database className="h-4 w-4 text-slate-400" />
                    <h2 className="text-sm font-semibold text-slate-900">Ingestion runs</h2>
                  </div>
                  <Badge tone="slate">EventBridge</Badge>
                </div>
                <div className="mt-4 space-y-3">
                  {data.runs.length === 0 ? (
                    <p className="text-xs leading-5 text-slate-400">No ingestion runs yet. Scheduled and manual runs will appear here.</p>
                  ) : (
                    data.runs.slice(0, 4).map((run) => (
                      <div key={run.id} className="flex items-start gap-3 rounded-xl bg-slate-50 p-3">
                        <div
                          className={cn(
                            "mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full",
                            run.status === "success"
                              ? "bg-emerald-100 text-emerald-600"
                              : run.status === "running" || run.status === "queued"
                                ? "bg-accent-100 text-accent-600"
                                : run.status === "partial"
                                  ? "bg-amber-100 text-amber-700"
                                  : "bg-rose-100 text-rose-600",
                          )}
                        >
                          {run.status === "success" ? (
                            <Check className="h-3.5 w-3.5" />
                          ) : run.status === "running" || run.status === "queued" ? (
                            <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <AlertTriangle className="h-3.5 w-3.5" />
                          )}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <p className="text-xs font-semibold capitalize text-slate-800">{run.status}</p>
                            <span className="text-[10px] text-slate-400">{timeAgo(run.startedAt)}</span>
                          </div>
                          <p className="mt-0.5 text-[11px] text-slate-500">
                            {run.trigger === "manual" ? "Manual" : "Scheduled"} · {run.filingsIngested} filings ·{" "}
                            {run.transactionsInserted} transactions · {run.clustersDetected} clusters
                          </p>
                          {run.errorMessage ? (
                            <p className="mt-1 line-clamp-2 text-[10px] leading-4 text-rose-600">{run.errorMessage}</p>
                          ) : null}
                        </div>
                      </div>
                    ))
                  )}
                </div>
                <div className="mt-4 flex items-center gap-2 border-t border-slate-100 pt-3 text-[10px] text-slate-400">
                  <Clock3 className="h-3 w-3" />
                  Scheduled every 30 minutes by EventBridge
                </div>
              </section>
            </aside>
          </div>

          <section id="activity" className="mt-8 scroll-mt-24">
            <SectionHeading
              title="Latest open-market buys"
              subtitle="Code P purchases across every issuer. Sales, awards and exercises are stored but not shown here"
              action={
                <a href="#filings" className="inline-flex items-center gap-1 text-xs font-semibold text-accent-600 hover:text-accent-800">
                  View filings
                  <ArrowRight className="h-3.5 w-3.5" />
                </a>
              }
            />
            <div className="mt-4 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[850px] text-left">
                  <thead className="border-b border-slate-100 bg-slate-50/80 text-[10px] uppercase tracking-[0.08em] text-slate-400">
                    <tr>
                      <th className="px-5 py-3.5 font-semibold">Issuer</th>
                      <th className="px-5 py-3.5 font-semibold">Insider</th>
                      <th className="px-5 py-3.5 font-semibold">Date</th>
                      <th className="px-5 py-3.5 font-semibold">Type</th>
                      <th className="px-5 py-3.5 text-right font-semibold">Shares</th>
                      <th className="px-5 py-3.5 text-right font-semibold">Price</th>
                      <th className="px-5 py-3.5 text-right font-semibold">Value</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 text-sm">
                    {data.recentTransactions.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="px-5 py-10 text-center text-sm text-slate-400">
                          No open-market purchases stored yet.
                        </td>
                      </tr>
                    ) : (
                      data.recentTransactions.map((transaction) => (
                        <tr key={transaction.id} className="hover:bg-slate-50/70">
                          <td className="px-5 py-3.5">
                            <div className="flex items-center gap-2.5">
                              <TickerMark ticker={transaction.ticker} size="sm" />
                              <div>
                                <p className="font-semibold text-slate-900">{transaction.ticker}</p>
                                <p className="max-w-40 truncate text-[10px] text-slate-400">{transaction.companyName}</p>
                              </div>
                            </div>
                          </td>
                          <td className="px-5 py-3.5">
                            <p className="font-medium text-slate-800">{transaction.insiderName}</p>
                            <p className="max-w-44 truncate text-[10px] text-slate-400">
                              {transaction.officerTitle ||
                                (transaction.isDirector ? "Director" : transaction.isOfficer ? "Officer" : "Reporting owner")}
                            </p>
                          </td>
                          <td className="whitespace-nowrap px-5 py-3.5 text-xs text-slate-500">
                            {formatDate(transaction.transactionDate, true)}
                          </td>
                          <td className="px-5 py-3.5">
                            <Badge
                              tone={
                                transaction.transactionCode === "P"
                                  ? "green"
                                  : transaction.transactionCode === "S"
                                    ? "rose"
                                    : "slate"
                              }
                            >
                              {transaction.transactionCode} · {transactionLabel(transaction.transactionCode)}
                            </Badge>
                          </td>
                          <td className="px-5 py-3.5 text-right font-mono text-xs text-slate-600">
                            {formatNumber(transaction.shares)}
                          </td>
                          <td className="px-5 py-3.5 text-right font-mono text-xs text-slate-600">
                            {transaction.price === null || transaction.price === 0 ? "—" : `$${transaction.price.toFixed(2)}`}
                          </td>
                          <td className="px-5 py-3.5 text-right font-semibold text-slate-900">
                            {transaction.value === null || transaction.value === 0
                              ? "—"
                              : formatCurrency(transaction.value, false)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          <div className="mt-8 grid items-start gap-6 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,0.75fr)]">
            <section id="filings" className="scroll-mt-24 rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
              <SectionHeading title="Latest Form 4 filings" subtitle="Raw ownership documents retained with accession-level provenance" />
              <div className="mt-4 divide-y divide-slate-100">
                {data.recentFilings.length === 0 ? (
                  <p className="py-6 text-center text-sm text-slate-400">No filings ingested yet.</p>
                ) : (
                  data.recentFilings.map((filing) => (
                    <a
                      key={filing.id}
                      href={filing.sourceUrl ?? undefined}
                      target={filing.sourceUrl ? "_blank" : undefined}
                      rel="noreferrer"
                      aria-disabled={!filing.sourceUrl}
                      className={cn("group flex items-center gap-3 py-3.5", !filing.sourceUrl && "pointer-events-none")}
                    >
                      <TickerMark ticker={filing.ticker} size="sm" />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <p className="text-sm font-semibold text-slate-900">{filing.ticker}</p>
                          <Badge tone={filing.source === "demo" ? "amber" : "sky"}>
                            {filing.source === "demo" ? "Demo" : "EDGAR"}
                          </Badge>
                          <span className="text-[10px] text-slate-400">Form {filing.formType}</span>
                        </div>
                        <p className="mt-0.5 truncate font-mono text-[10px] text-slate-400">{filing.accessionNumber}</p>
                      </div>
                      <div className="text-right">
                        <p className="text-xs text-slate-600">{formatDate(filing.filedAt, true)}</p>
                        <p className="mt-0.5 text-[10px] text-slate-400">
                          {filing.transactionCount} transaction{filing.transactionCount === 1 ? "" : "s"}
                        </p>
                      </div>
                      {filing.sourceUrl ? (
                        <ExternalLink className="h-3.5 w-3.5 shrink-0 text-slate-300 transition group-hover:text-accent-600" aria-hidden />
                      ) : null}
                    </a>
                  ))
                )}
              </div>
            </section>

            <section id="alerts" className="scroll-mt-24 rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(16,24,40,0.03)]">
              <SectionHeading
                title="Alert stream"
                subtitle="In-app and SNS/SES delivery"
                action={
                  <button
                    type="button"
                    onClick={() => void sendTestAlert()}
                    className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 hover:bg-slate-50"
                  >
                    Send test
                  </button>
                }
              />
              <div className="mt-4 space-y-3">
                {data.alerts.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-slate-200 py-8 text-center">
                    <Bell className="mx-auto h-6 w-6 text-slate-300" />
                    <p className="mt-2 text-xs text-slate-400">No alerts yet. New clusters will appear here.</p>
                  </div>
                ) : (
                  data.alerts.map((alert) => (
                    <article key={alert.id} className="rounded-xl border border-slate-100 bg-slate-50/70 p-3.5">
                      <div className="flex items-start gap-2.5">
                        <div
                          className={cn(
                            "mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full",
                            alert.status === "delivered" || alert.status === "sent"
                              ? "bg-emerald-100 text-emerald-600"
                              : alert.status === "failed"
                                ? "bg-rose-100 text-rose-600"
                                : "bg-amber-100 text-amber-700",
                          )}
                        >
                          {alert.status === "delivered" || alert.status === "sent" ? (
                            <Check className="h-3.5 w-3.5" />
                          ) : alert.status === "failed" ? (
                            <AlertTriangle className="h-3.5 w-3.5" />
                          ) : (
                            <Clock3 className="h-3.5 w-3.5" />
                          )}
                        </div>
                        <div className="min-w-0 flex-1">
                          <p className="text-xs font-semibold leading-5 text-slate-800">{alert.subject}</p>
                          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                            <Badge tone={alert.channel === "sns" ? "sky" : "slate"}>{alert.channel}</Badge>
                            <Badge tone={alert.status === "failed" ? "rose" : "green"}>{alert.status}</Badge>
                            <span className="text-[10px] text-slate-400">{timeAgo(alert.createdAt)}</span>
                          </div>
                          {alert.error ? <p className="mt-1.5 text-[10px] text-rose-600">{alert.error}</p> : null}
                        </div>
                        {alert.clusterId ? (
                          <button
                            type="button"
                            onClick={() => setSelectedClusterId(alert.clusterId)}
                            className="text-slate-400 hover:text-accent-600"
                            aria-label="Open related cluster"
                          >
                            <ChevronRight className="h-4 w-4" />
                          </button>
                        ) : null}
                      </div>
                    </article>
                  ))
                )}
                {latestAlert?.destination ? (
                  <p className="pt-1 text-center text-[10px] text-slate-400">Latest destination · {latestAlert.destination}</p>
                ) : null}
              </div>
            </section>
          </div>

          <footer className="mt-8 flex flex-col gap-3 rounded-2xl border border-slate-200 bg-white px-5 py-4 text-[11px] text-slate-400 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-emerald-500" />
              Every live transaction links to its SEC filing · Research signal, not investment advice
            </div>
            <div className="flex items-center gap-3">
              <span>FastAPI · PostgreSQL · React</span>
              <span className="text-slate-300">|</span>
              <span>AWS Lambda · EventBridge · Cognito</span>
            </div>
          </footer>
        </main>
      </div>

      {syncOpen ? (
        <SyncDialog
          open
          onClose={() => setSyncOpen(false)}
          onSynced={refresh}
        />
      ) : null}

      {selectedClusterId ? (
        <ClusterDetail
          key={selectedClusterId}
          clusterId={selectedClusterId}
          onClose={() => setSelectedClusterId(null)}
          onChanged={refresh}
          onTestAlert={async () => {
            await sendTestAlert();
          }}
        />
      ) : null}

      {toast ? (
        <div
          className={cn(
            "fixed bottom-5 right-5 z-[60] flex max-w-md items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-white shadow-2xl",
            toast.tone === "success" ? "bg-slate-950" : "bg-rose-700",
          )}
        >
          {toast.tone === "success" ? <CheckCircle2 className="h-4 w-4 text-emerald-400" /> : <AlertTriangle className="h-4 w-4" />}
          {toast.message}
          <button type="button" onClick={() => setToast(null)} className="ml-2 text-white/60 hover:text-white" aria-label="Dismiss notification">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : null}
    </div>
  );
}