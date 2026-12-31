import { ExternalLink, LoaderCircle, MessageCircleQuestion } from "lucide-react";
import type { FormEvent } from "react";
import { useEffect, useState } from "react";
import { api, UnauthorizedError } from "../lib/api";
import type { ClusterQuestions, QuestionStep, QuestionView } from "../lib/types";

const POLL_MS = 2_000;
const MAX_LENGTH = 500;
const MAX_POLL_ERRORS = 5;
const SUGGESTIONS = [
  "What did the company report shortly before these purchases?",
  "Have these insiders bought or sold before?",
  "What risks do the latest filings mention?",
];

const isPending = (question: QuestionView) => question.status === "queued" || question.status === "running";

function describeStep(step: QuestionStep): string {
  if (step.tool === "search_filings") return `Searched filings for “${step.input.query ?? ""}”`;
  if (step.tool === "read_section") return `Read “${step.input.section ?? "a section"}”`;
  if (step.tool === "get_insider_history") return `Checked past trades by ${step.input.insider_name ?? "an insider"}`;
  return "Looked up evidence";
}

/** Questions about one cluster. Shows nothing when the server has them turned off. */
export function AskPanel({ clusterId }: { clusterId: string }) {
  const [state, setState] = useState<ClusterQuestions | null>(null);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const pendingId = state?.questions.find(isPending)?.id;

  useEffect(() => {
    let cancelled = false;
    api<ClusterQuestions>(`/api/clusters/${clusterId}/questions`)
      .then((payload) => {
        if (!cancelled) setState(payload);
      })
      .catch((caught: unknown) => {
        if (!cancelled) setError(caught instanceof Error ? caught.message : "Could not load questions.");
      });
    return () => {
      cancelled = true;
    };
  }, [clusterId, reloadToken]);

  useEffect(() => {
    if (!pendingId) return;
    let cancelled = false;
    let timer: number | undefined;
    let failures = 0;

    async function poll() {
      try {
        const latest = await api<QuestionView>(`/api/questions/${pendingId}`);
        if (cancelled) return;
        failures = 0;
        setError(null);
        setState((current) => current && {
          ...current,
          questions: current.questions.map((item) => (item.id === latest.id ? latest : item)),
        });
        if (!isPending(latest)) {
          setReloadToken((value) => value + 1); // a question that never started is not counted
          return;
        }
      } catch (caught) {
        if (cancelled) return;
        failures += 1;
        if (caught instanceof UnauthorizedError) {
          setError(caught.message);
          return;
        }
        if (failures >= MAX_POLL_ERRORS) {
          setError("Lost the connection. Reopen this cluster to see the answer.");
          return;
        }
      }
      timer = window.setTimeout(() => void poll(), POLL_MS);
    }

    timer = window.setTimeout(() => void poll(), POLL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [pendingId]);

  async function ask(question: string) {
    setSending(true);
    setError(null);
    try {
      const { id } = await api<{ id: string }>("/api/questions", { method: "POST", body: { clusterId, question } });
      // Shown from here on, not re-read first: if that read failed, asking again would be billed twice.
      const queued: QuestionView = {
        id, clusterId, question, status: "queued", answer: null, citations: null, error: null, steps: [],
        createdAt: new Date().toISOString(),
      };
      setState((current) => current && {
        ...current,
        remaining: Math.max(0, current.remaining - 1),
        questions: [queued, ...current.questions.filter((item) => item.id !== id)],
      });
      setReloadToken((value) => value + 1); // replaces a reload that started before this question was stored
      setText("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not send the question.");
    } finally {
      setSending(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (text.trim()) void ask(text.trim());
  }

  if (!state) {
    if (!error) return null;
    return (
      <p role="alert" className="text-sm text-rose-700">
        Questions could not be loaded.{" "}
        <button
          type="button"
          onClick={() => {
            setError(null);
            setReloadToken((value) => value + 1);
          }}
          className="font-semibold text-accent-600"
        >
          Try again
        </button>
      </p>
    );
  }
  if (!state.enabled) return null;

  const busy = sending || Boolean(pendingId);
  const blocked = busy || state.remaining === 0;

  return (
    <section aria-labelledby="ask-heading">
      <div className="flex items-center gap-2">
        <MessageCircleQuestion className="h-4 w-4 text-slate-500" aria-hidden />
        <h4 id="ask-heading" className="text-sm font-semibold text-slate-900">Ask about this cluster</h4>
      </div>

      <form onSubmit={submit} className="mt-3 flex flex-col gap-2 sm:flex-row">
        <label htmlFor="ask-input" className="sr-only">Your question</label>
        <input
          id="ask-input"
          value={text}
          onChange={(event) => setText(event.target.value)}
          maxLength={MAX_LENGTH}
          placeholder="Ask about the company’s filings or these insiders"
          className="min-w-0 flex-1 rounded-xl border border-slate-300 px-4 py-2.5 text-sm text-slate-900 placeholder:text-slate-500 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-600"
        />
        <button
          type="submit"
          disabled={blocked || text.trim().length < 3}
          className="inline-flex items-center justify-center gap-2 rounded-xl bg-accent-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-accent-800 disabled:opacity-50"
        >
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden /> : null}
          {busy ? "Working…" : "Ask"}
        </button>
      </form>

      {state.questions.length === 0 && state.remaining > 0 ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {SUGGESTIONS.map((suggestion) => (
            <button
              key={suggestion}
              type="button"
              disabled={blocked}
              onClick={() => void ask(suggestion)}
              className="rounded-lg border border-slate-200 px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {suggestion}
            </button>
          ))}
        </div>
      ) : null}

      <p className="mt-2 text-xs text-slate-500">
        {state.remaining === 0
          ? "You have no questions left for now. The limit covers the last 24 hours."
          : `${state.remaining} question${state.remaining === 1 ? "" : "s"} left today. AI can make mistakes, so check the sources.`}
      </p>
      {error ? <p role="alert" className="mt-2 text-sm text-rose-700">{error}</p> : null}

      <div aria-live="polite" className="mt-4 space-y-3">
        {state.questions.map((question) => (
          <QuestionCard key={question.id} question={question} />
        ))}
      </div>
    </section>
  );
}

function QuestionCard({ question }: { question: QuestionView }) {
  const citations = question.citations ?? [];
  return (
    <article className="rounded-xl border border-slate-200 p-4">
      <h5 className="break-words text-sm font-semibold text-slate-900">{question.question}</h5>

      {isPending(question) ? (
        <ol className="mt-2 space-y-1 text-sm text-slate-600">
          {question.steps.map((step, index) => (
            <li key={index} className="break-words">{describeStep(step)}</li>
          ))}
          <li className="flex items-center gap-2">
            <LoaderCircle className="h-3.5 w-3.5 shrink-0 animate-spin text-accent-600" aria-hidden />
            {question.steps.length ? "Reading the results…" : "Looking at the evidence…"}
          </li>
        </ol>
      ) : null}

      {question.status === "failed" ? <p className="mt-2 text-sm text-rose-700">{question.error}</p> : null}

      {question.answer ? (
        <p className="mt-2 max-w-[70ch] whitespace-pre-line break-words text-sm leading-6 text-slate-700">
          {question.answer.map((segment, index) => (
            <span key={index}>
              {segment.text}
              {segment.citations.map((number) => (
                <a
                  key={number}
                  href={`#${question.id}-${number}`}
                  aria-label={`Source ${number}`}
                  className="ml-0.5 rounded px-1 text-xs font-semibold text-accent-600 hover:bg-accent-50 hover:text-accent-800"
                >
                  [{number}]
                </a>
              ))}
            </span>
          ))}
        </p>
      ) : null}

      {question.answer && citations.length === 0 ? (
        <p className="mt-2 text-xs text-amber-800">This answer cites no source, so treat it with care.</p>
      ) : null}

      {citations.length > 0 ? (
        <ol className="mt-3 space-y-2 border-t border-slate-100 pt-3">
          {citations.map((citation) => (
            <li
              key={citation.number}
              id={`${question.id}-${citation.number}`}
              className="flex gap-2 rounded-lg p-1.5 text-xs text-slate-600 target:bg-accent-50"
            >
              <span className="font-semibold text-slate-900">{citation.number}.</span>
              <div className="min-w-0">
                {citation.url ? (
                  <a
                    href={citation.url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-semibold text-accent-600 hover:text-accent-800"
                  >
                    {citation.title}
                    <ExternalLink className="h-3 w-3 shrink-0" aria-hidden />
                    <span className="sr-only">(opens SEC filing in a new tab)</span>
                  </a>
                ) : (
                  <span className="font-semibold text-slate-800">{citation.title}</span>
                )}
                <p className="mt-0.5 whitespace-pre-line break-words leading-5">{citation.quote}</p>
              </div>
            </li>
          ))}
        </ol>
      ) : null}
    </article>
  );
}
