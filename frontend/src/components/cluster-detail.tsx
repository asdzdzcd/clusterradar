
import {
  Bell,
  CalendarDays,
  Check,
  ExternalLink,
  FileText,
  LoaderCircle,
  RotateCcw,
  ShieldCheck,
  UserCheck,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { ClusterDetail as ClusterDetailType } from "../lib/types";
import { AskPanel } from "./ask-panel";
import {
  Badge,
  formatDate,
  formatNumber,
  Modal,
  ModalCloseButton,
  ScoreRing,
  TickerMark,
  transactionLabel,
} from "./shared";

export function ClusterDetail({
  clusterId,
  onClose,
  onChanged,
  onTestAlert,
}: {
  clusterId: string | null;
  onClose: () => void;
  onChanged: () => Promise<void>;
  onTestAlert: () => Promise<void>;
}) {
  const [cluster, setCluster] = useState<ClusterDetailType | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [updating, setUpdating] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (!clusterId) return;
    let cancelled = false;

    async function load() {
      try {
        const payload = await api<ClusterDetailType>(`/api/clusters/${clusterId}`);
        if (cancelled) return;
        setCluster(payload);
        setError(null);
      } catch (caught) {
        if (!cancelled) {
          setError(caught instanceof Error ? caught.message : "Could not load cluster.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [clusterId, reloadToken]);

  function retry() {
    setLoading(true);
    setError(null);
    setCluster(null);
    setReloadToken((value) => value + 1);
  }

  async function toggleStatus() {
    if (!cluster) return;
    setUpdating(true);
    try {
      const next: ClusterDetailType["status"] = cluster.status === "dismissed" ? "active" : "dismissed";
      await api(`/api/clusters/${cluster.id}`, { method: "PATCH", body: { status: next } });
      setCluster((current) => (current ? { ...current, status: next } : current));
      await onChanged();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not update cluster.");
    } finally {
      setUpdating(false);
    }
  }

  const startMs = cluster ? Date.parse(`${cluster.windowStart}T00:00:00Z`) : 0;
  const endMs = cluster ? Date.parse(`${cluster.windowEnd}T00:00:00Z`) : 0;
  const span = Math.max(1, endMs - startMs);

  return (
    <Modal open={Boolean(clusterId)} onClose={onClose} maxWidth="max-w-5xl">
      <div className="flex items-start justify-between border-b border-slate-100 px-6 py-5">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent-600">Cluster investigation</p>
          <h2 className="mt-1 text-lg font-semibold text-slate-950">Rule evidence &amp; source filings</h2>
        </div>
        <ModalCloseButton onClose={onClose} />
      </div>

      {loading ? (
        <div className="grid min-h-96 place-items-center">
          <div className="text-center text-slate-500">
            <LoaderCircle className="mx-auto h-7 w-7 animate-spin text-accent-600" />
            <p className="mt-3 text-sm">Loading cluster evidence…</p>
          </div>
        </div>
      ) : error && !cluster ? (
        <div className="grid min-h-96 place-items-center p-8 text-center">
          <div>
            <p className="font-semibold text-rose-700">{error}</p>
            <button type="button" onClick={retry} className="mt-3 text-sm font-semibold text-accent-600">
              Try again
            </button>
          </div>
        </div>
      ) : cluster ? (
        <>
          <div className="max-h-[calc(100vh-13rem)] overflow-y-auto">
            <div className="border-b border-slate-100 bg-slate-50/60 px-6 py-6">
              <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-center gap-4">
                  <TickerMark ticker={cluster.ticker} size="lg" />
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-2xl font-semibold tracking-tight text-slate-950">{cluster.ticker}</h3>
                      {cluster.isDemo ? <Badge tone="amber">Demo data</Badge> : <Badge tone="green">SEC filing</Badge>}
                      {cluster.status === "dismissed" ? <Badge tone="rose">Dismissed</Badge> : null}
                    </div>
                    <p className="mt-1 text-sm text-slate-600">{cluster.companyName}</p>
                    <p className="mt-0.5 text-xs text-slate-400">CIK {cluster.cik}</p>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <div className="text-right">
                    <p className="text-xs uppercase tracking-wide text-slate-400">Signal score</p>
                    <p className="text-xs text-slate-500">Strength + seniority + value</p>
                  </div>
                  <ScoreRing score={cluster.score} size={64} />
                </div>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-px border-b border-slate-100 bg-slate-100 sm:grid-cols-4">
              {[
                ["Distinct insiders", cluster.insiderCount],
                ["Buy transactions", cluster.transactionCount],
                ["Aggregate value", `$${formatNumber(cluster.totalValue)}`],
                ["Total shares", formatNumber(cluster.totalShares)],
              ].map(([label, value]) => (
                <div key={label} className="bg-white px-6 py-4">
                  <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">{label}</p>
                  <p className="mt-1 text-xl font-semibold text-slate-950">{value}</p>
                </div>
              ))}
            </div>

            <div className="space-y-6 px-6 py-6">
              <div className="rounded-xl border border-accent-100 bg-accent-50/60 p-4">
                <div className="flex items-start gap-3">
                  <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-accent-600" />
                  <div>
                    <p className="text-sm font-semibold text-accent-950">Why this triggered</p>
                    <p className="mt-1 text-sm leading-6 text-accent-900">
                      {cluster.insiderCount} distinct insiders bought {cluster.ticker} between {formatDate(cluster.windowStart)} and {formatDate(cluster.windowEnd)}.
                      Every transaction is an open-market purchase (code P) of common stock. Sales, awards, option exercises, tax withholding and amended-away rows are excluded.
                    </p>
                    <p className="mt-2 font-mono text-[10px] text-accent-700">{cluster.ruleVersion}</p>
                  </div>
                </div>
              </div>

              <AskPanel key={cluster.id} clusterId={cluster.id} />

              <div>
                <div className="flex items-center gap-2">
                  <CalendarDays className="h-4 w-4 text-slate-400" />
                  <h4 className="text-sm font-semibold text-slate-900">Purchase timeline</h4>
                </div>
                <div className="mt-5 px-2 pb-2 pt-8">
                  <div className="relative h-1 rounded-full bg-slate-200">
                    <div className="absolute inset-0 rounded-full bg-accent-200" />
                    {cluster.transactions.map((transaction, index) => {
                      const dateMs = Date.parse(`${transaction.transactionDate}T00:00:00Z`);
                      const left = Math.min(100, Math.max(0, ((dateMs - startMs) / span) * 100));
                      return (
                        <div
                          key={transaction.id}
                          className="group absolute top-1/2 -translate-x-1/2 -translate-y-1/2"
                          style={{ left: `${left}%` }}
                        >
                          <div className="h-4 w-4 rounded-full border-[3px] border-white bg-accent-600 shadow-sm" />
                          <div
                            className={`absolute bottom-6 w-max max-w-40 rounded-lg bg-slate-950 px-2.5 py-1.5 text-[10px] text-white opacity-0 shadow-lg transition group-hover:opacity-100 ${
                              index % 2 === 0 ? "left-0" : "right-0"
                            }`}
                          >
                            {transaction.insiderName} · {formatDate(transaction.transactionDate)}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  <div className="mt-3 flex justify-between text-[11px] text-slate-400">
                    <span>{formatDate(cluster.windowStart, true)}</span>
                    <span>{formatDate(cluster.windowEnd, true)}</span>
                  </div>
                </div>
              </div>

              <div>
                <div className="flex items-center gap-2">
                  <UserCheck className="h-4 w-4 text-slate-400" />
                  <h4 className="text-sm font-semibold text-slate-900">Participating insiders</h4>
                </div>
                <div className="mt-3 grid gap-2 sm:grid-cols-2">
                  {cluster.members.map((member) => (
                    <div key={member.id} className="flex items-center justify-between rounded-xl border border-slate-200 p-3.5">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-semibold text-slate-900">{member.name}</p>
                        <p className="mt-0.5 truncate text-xs text-slate-500">
                          {member.officerTitle || (member.isDirector ? "Director" : "Reporting owner")}
                        </p>
                        <div className="mt-1.5 flex gap-1">
                          {member.isOfficer ? <Badge tone="accent">Officer</Badge> : null}
                          {member.isDirector ? <Badge tone="slate">Director</Badge> : null}
                        </div>
                      </div>
                      <div className="pl-3 text-right">
                        <p className="text-sm font-semibold text-slate-900">${formatNumber(member.totalValue)}</p>
                        <p className="mt-0.5 text-[11px] text-slate-400">
                          {member.transactionCount} transaction{member.transactionCount === 1 ? "" : "s"}
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <FileText className="h-4 w-4 text-slate-400" />
                    <h4 className="text-sm font-semibold text-slate-900">Underlying transactions</h4>
                  </div>
                  <span className="text-xs text-slate-400">Each row links to its SEC filing</span>
                </div>
                <div className="mt-3 overflow-x-auto rounded-xl border border-slate-200">
                  <table className="w-full min-w-[720px] text-left text-sm">
                    <thead className="bg-slate-50 text-[10px] uppercase tracking-wide text-slate-500">
                      <tr>
                        <th className="px-4 py-3 font-semibold">Date</th>
                        <th className="px-4 py-3 font-semibold">Insider</th>
                        <th className="px-4 py-3 font-semibold">Transaction</th>
                        <th className="px-4 py-3 text-right font-semibold">Shares</th>
                        <th className="px-4 py-3 text-right font-semibold">Price</th>
                        <th className="px-4 py-3 text-right font-semibold">Value</th>
                        <th className="px-4 py-3 text-right font-semibold">Filing</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {cluster.transactions.map((transaction) => (
                        <tr key={transaction.id} className="hover:bg-slate-50/70">
                          <td className="whitespace-nowrap px-4 py-3 text-slate-600">
                            {formatDate(transaction.transactionDate, true)}
                          </td>
                          <td className="px-4 py-3">
                            <p className="font-medium text-slate-900">{transaction.insiderName}</p>
                            <p className="text-[11px] text-slate-400">{transaction.officerTitle || "Reporting owner"}</p>
                          </td>
                          <td className="px-4 py-3">
                            <Badge tone={transaction.transactionCode === "P" ? "green" : "slate"}>
                              {transaction.transactionCode} · {transactionLabel(transaction.transactionCode)}
                            </Badge>
                          </td>
                          <td className="px-4 py-3 text-right font-mono text-xs text-slate-700">
                            {formatNumber(transaction.shares)}
                          </td>
                          <td className="px-4 py-3 text-right font-mono text-xs text-slate-700">
                            {transaction.price === null ? "—" : `$${transaction.price.toFixed(2)}`}
                          </td>
                          <td className="px-4 py-3 text-right font-semibold text-slate-900">
                            {transaction.value === null ? "—" : `$${formatNumber(transaction.value)}`}
                          </td>
                          <td className="px-4 py-3 text-right">
                            {transaction.sourceUrl ? (
                              <a
                                href={transaction.sourceUrl}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-1 text-xs font-semibold text-accent-600 hover:text-accent-800"
                              >
                                Form 4
                                <ExternalLink className="h-3 w-3" aria-hidden />
                                <span className="sr-only">(opens SEC filing in a new tab)</span>
                              </a>
                            ) : (
                              <span className="text-xs text-slate-400">Demo row</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <p className="text-xs leading-5 text-slate-400">
                Cluster buys can have many explanations, including pre-arranged trading plans and routine director purchases.
                This signal is for research triage, not investment advice.
              </p>
            </div>
          </div>

          <div className="flex flex-col gap-3 border-t border-slate-100 px-6 py-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="text-xs text-slate-400">
              First detected {formatDate(cluster.firstDetectedAt, true)} · Last evaluated {formatDate(cluster.lastEvaluatedAt, true)}
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => void onTestAlert()}
                className="inline-flex items-center gap-2 rounded-xl border border-slate-300 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
              >
                <Bell className="h-4 w-4" />
                Test alert
              </button>
              <button
                type="button"
                onClick={() => void toggleStatus()}
                disabled={updating}
                className={`inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50 ${
                  cluster.status === "dismissed" ? "bg-emerald-600 hover:bg-emerald-700" : "bg-slate-900 hover:bg-slate-800"
                }`}
              >
                {updating ? (
                  <LoaderCircle className="h-4 w-4 animate-spin" />
                ) : cluster.status === "dismissed" ? (
                  <RotateCcw className="h-4 w-4" />
                ) : (
                  <X className="h-4 w-4" />
                )}
                {cluster.status === "dismissed" ? "Restore cluster" : "Dismiss cluster"}
              </button>
            </div>
          </div>
          {error ? <p className="px-6 pb-4 text-right text-xs text-rose-600">{error}</p> : null}
        </>
      ) : null}
    </Modal>
  );
}

export function StatusIcon({ status }: { status: string }) {
  if (status === "success" || status === "sent" || status === "delivered") {
    return <Check className="h-3.5 w-3.5 text-emerald-600" />;
  }
  return <LoaderCircle className="h-3.5 w-3.5 text-amber-600" />;
}