import { AlertCircle, CheckCircle2, LoaderCircle, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import type { DashboardData, IngestionRunView } from "../lib/types";
import { Badge, Modal, ModalCloseButton, cn } from "./shared";

const FINISHED = new Set(["success", "partial", "failed", "skipped"]);

/**
 * Starts an ingestion run and follows it. The run happens in the background
 * (the ingest Lambda in AWS) because scanning a day of EDGAR filings takes
 * longer than an API request may last, so the dialog polls the run's status.
 */
export function SyncDialog({
  open,
  onClose,
  onSynced,
}: {
  open: boolean;
  onClose: () => void;
  onSynced: () => Promise<void>;
}) {
  const [runId, setRunId] = useState<string | null>(null);
  const [run, setRun] = useState<IngestionRunView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<number | null>(null);
  // Keep the latest callback without restarting the polling loop on every parent render.
  const onSyncedRef = useRef(onSynced);
  useEffect(() => {
    onSyncedRef.current = onSynced;
  }, [onSynced]);

  const running = starting || (runId !== null && (run === null || !FINISHED.has(run.status)));

  useEffect(() => {
    if (!runId) return;
    let cancelled = false;

    async function poll() {
      try {
        const data = await api<DashboardData>("/api/dashboard");
        if (cancelled) return;
        const current = data.runs.find((item) => item.id === runId) ?? null;
        setRun(current);
        if (current && FINISHED.has(current.status)) {
          await onSyncedRef.current();
          return;
        }
      } catch (caught) {
        if (!cancelled) setError(caught instanceof Error ? caught.message : "Could not read the run status.");
        return;
      }
      timer.current = window.setTimeout(() => void poll(), 3000);
    }

    void poll();
    return () => {
      cancelled = true;
      if (timer.current) window.clearTimeout(timer.current);
    };
  }, [runId]);

  async function start() {
    setStarting(true);
    setError(null);
    setRun(null);
    try {
      const response = await api<{ runId: string }>("/api/ingest", { method: "POST" });
      setRunId(response.runId);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not start the sync.");
    } finally {
      setStarting(false);
    }
  }

  const finished = run !== null && FINISHED.has(run.status);

  return (
    <Modal open={open} onClose={onClose} maxWidth="max-w-xl">
      <div className="flex items-start justify-between border-b border-slate-100 px-6 py-5">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold text-slate-950">Sync SEC EDGAR</h2>
            <Badge tone="sky">Form 4</Badge>
          </div>
          <p className="mt-1 text-sm text-slate-500">Scan every Form 4 filed recently and re-run the rule engine.</p>
        </div>
        <ModalCloseButton onClose={onClose} />
      </div>

      <div className="space-y-5 px-6 py-5">
        <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs leading-5 text-slate-600">
          <p className="font-semibold text-slate-800">What a sync does</p>
          <p className="mt-1">
            Reads EDGAR&apos;s daily index for the last week, fetches each new Form 4 (about 500 a day across the whole
            market), stores the transactions, then looks for clusters and sends alerts. Each run handles up to 600
            filings and the next one continues where it stopped, so the first sync can take a few runs. Requests stay
            under the SEC&apos;s limit of 10 a second.
          </p>
        </div>

        {running ? (
          <div className="flex items-center gap-3 rounded-xl border border-accent-200 bg-accent-50 p-4 text-sm text-accent-900" role="status">
            <LoaderCircle className="h-5 w-5 shrink-0 animate-spin" aria-hidden />
            <div>
              <p className="font-semibold">{run?.status === "running" ? "Reading filings from SEC EDGAR…" : "Starting the run…"}</p>
              <p className="mt-0.5 text-xs text-accent-700">
                {run ? `${run.filingsIngested} filings stored so far.` : "This runs in the background; you can close this dialog."}
              </p>
            </div>
          </div>
        ) : null}

        {error ? (
          <div className="flex gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800" role="alert">
            <AlertCircle className="h-5 w-5 shrink-0" aria-hidden />
            <div>
              <p className="font-semibold">Sync problem</p>
              <p className="mt-1 text-xs leading-5">{error}</p>
            </div>
          </div>
        ) : null}

        {finished && run ? (
          <div
            className={cn(
              "rounded-xl border p-4",
              run.status === "success"
                ? "border-emerald-200 bg-emerald-50"
                : run.status === "failed"
                  ? "border-rose-200 bg-rose-50"
                  : "border-amber-200 bg-amber-50",
            )}
          >
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              {run.status === "success" ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-600" aria-hidden />
              ) : (
                <AlertCircle className="h-4 w-4 text-amber-700" aria-hidden />
              )}
              Sync finished · {run.status}
            </div>
            <dl className="mt-3 grid grid-cols-4 gap-2 text-center">
              {(
                [
                  ["Days read", run.daysScanned],
                  ["New filings", run.filingsIngested],
                  ["Transactions", run.transactionsInserted],
                  ["Clusters", run.clustersDetected],
                ] as const
              ).map(([label, value]) => (
                <div key={label} className="rounded-lg bg-white/70 px-2 py-2">
                  <dt className="text-[10px] uppercase tracking-wide text-slate-500">{label}</dt>
                  <dd className="mt-0.5 text-lg font-semibold text-slate-900">{value}</dd>
                </div>
              ))}
            </dl>
            {run.errorMessage ? (
              <details className="mt-3 text-xs text-slate-600">
                <summary className="cursor-pointer font-medium">Warnings</summary>
                <pre className="mt-2 max-h-28 overflow-y-auto whitespace-pre-wrap font-sans">{run.errorMessage}</pre>
              </details>
            ) : null}
            {run.filingsSeen > run.filingsIngested && run.status !== "failed" ? (
              <p className="mt-3 text-xs text-slate-600">
                {run.filingsSeen - run.filingsIngested} filings are left for the next run.
              </p>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="flex items-center justify-end gap-3 border-t border-slate-100 px-6 py-4">
        <button
          type="button"
          onClick={onClose}
          className="rounded-xl px-4 py-2.5 text-sm font-semibold text-slate-600 hover:bg-slate-100"
        >
          {finished ? "Done" : "Close"}
        </button>
        <button
          type="button"
          onClick={() => void start()}
          disabled={running}
          className="inline-flex items-center gap-2 rounded-xl bg-slate-950 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <RefreshCw className={cn("h-4 w-4", running && "animate-spin")} aria-hidden />
          {running ? "Syncing…" : finished ? "Run again" : "Start sync"}
        </button>
      </div>
    </Modal>
  );
}
