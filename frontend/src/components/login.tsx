import type { CognitoUser } from "amazon-cognito-identity-js";
import { LoaderCircle, Lock, Radar } from "lucide-react";
import { type FormEvent, useState } from "react";
import { completeNewPassword, signIn } from "../lib/auth";

const inputClass =
  "mt-1.5 w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm outline-none focus:border-accent-500 focus:ring-4 focus:ring-accent-100";

export function Login({ onSignedIn }: { onSignedIn: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [challengeUser, setChallengeUser] = useState<CognitoUser | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (challengeUser) {
        await completeNewPassword(challengeUser, newPassword);
        onSignedIn();
        return;
      }
      const result = await signIn(email.trim(), password);
      if (result.kind === "new-password-required") setChallengeUser(result.user);
      else onSignedIn();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-[#0c1424] px-4">
      <form onSubmit={submit} className="w-full max-w-sm rounded-2xl bg-white p-7 shadow-2xl">
        <div className="flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-emerald-500 text-slate-950">
            <Radar className="h-5 w-5" strokeWidth={2.4} aria-hidden />
          </div>
          <div>
            <h1 className="text-base font-semibold text-slate-950">ClusterRadar</h1>
            <p className="text-xs text-slate-500">Analyst sign-in</p>
          </div>
        </div>

        {challengeUser ? (
          <div className="mt-6">
            <p className="text-sm text-slate-600">Your account uses a temporary password. Choose a new one to continue.</p>
            <label htmlFor="new-password" className="mt-4 block text-xs font-semibold text-slate-600">
              New password
            </label>
            <input
              id="new-password"
              type="password"
              autoComplete="new-password"
              required
              minLength={12}
              value={newPassword}
              onChange={(event) => setNewPassword(event.target.value)}
              className={inputClass}
            />
            <p className="mt-1.5 text-xs text-slate-500">At least 12 characters, with upper and lower case letters and a number.</p>
          </div>
        ) : (
          <div className="mt-6 space-y-4">
            <div>
              <label htmlFor="email" className="block text-xs font-semibold text-slate-600">
                Email
              </label>
              <input
                id="email"
                type="email"
                autoComplete="username"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                className={inputClass}
              />
            </div>
            <div>
              <label htmlFor="password" className="block text-xs font-semibold text-slate-600">
                Password
              </label>
              <input
                id="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className={inputClass}
              />
            </div>
          </div>
        )}

        {error ? (
          <p role="alert" className="mt-4 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {error}
          </p>
        ) : null}

        <button
          type="submit"
          disabled={busy}
          className="mt-6 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-slate-950 px-4 py-3 text-sm font-semibold text-white transition hover:bg-slate-800 disabled:opacity-60"
        >
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden /> : <Lock className="h-4 w-4" aria-hidden />}
          {challengeUser ? "Set password and sign in" : "Sign in"}
        </button>
        <p className="mt-4 text-center text-xs text-slate-500">Accounts are created by an administrator.</p>
      </form>
    </main>
  );
}
