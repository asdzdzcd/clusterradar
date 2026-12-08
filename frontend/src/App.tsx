import { LoaderCircle } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { RadarDashboard } from "./components/dashboard";
import { Login } from "./components/login";
import { api, UnauthorizedError } from "./lib/api";
import { authDisabled, currentEmail, getIdToken, signOut } from "./lib/auth";
import type { DashboardData } from "./lib/types";

type State =
  | { kind: "loading" }
  | { kind: "signed-out" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: DashboardData; email: string | null };

export function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

  const load = useCallback(async () => {
    setState({ kind: "loading" });
    if (!authDisabled && !(await getIdToken())) {
      setState({ kind: "signed-out" });
      return;
    }
    try {
      const [data, email] = await Promise.all([api<DashboardData>("/api/dashboard"), currentEmail()]);
      setState({ kind: "ready", data, email });
    } catch (caught) {
      if (caught instanceof UnauthorizedError) setState({ kind: "signed-out" });
      else setState({ kind: "error", message: caught instanceof Error ? caught.message : "Could not load the radar." });
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function handleSignOut() {
    signOut();
    setState({ kind: "signed-out" });
  }

  if (state.kind === "signed-out") return <Login onSignedIn={() => void load()} />;
  if (state.kind === "ready") {
    return <RadarDashboard initialData={state.data} userEmail={state.email} onSignOut={authDisabled ? null : handleSignOut} />;
  }
  return (
    <main className="grid min-h-screen place-items-center px-4 text-center">
      {state.kind === "loading" ? (
        <div className="text-slate-500">
          <LoaderCircle className="mx-auto h-7 w-7 animate-spin text-accent-600" aria-hidden />
          <p className="mt-3 text-sm">Loading the radar…</p>
        </div>
      ) : (
        <div>
          <p className="font-semibold text-rose-700">{state.message}</p>
          <button type="button" onClick={() => void load()} className="mt-3 text-sm font-semibold text-accent-600">
            Try again
          </button>
        </div>
      )}
    </main>
  );
}
