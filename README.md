# ClusterRadar

Watches SEC EDGAR for **insider cluster buying**: several different insiders of the same company buying its stock on the open market within a short window. A single insider buy is noisy. Three directors and the CFO buying with their own money in the same fortnight is a signal worth a look.

```
EventBridge (30 min) ─► ingest Lambda ─► SEC EDGAR daily index ─► Form 4 XML
                              │
                              ▼
                       RDS PostgreSQL ◄── FastAPI (Lambda + HTTP API) ◄── React dashboard
                              │                     ▲                       (Cognito sign-in)
                              └─► SNS email alerts  └── Cognito JWT check
```

## How detection works

1. **Ingestion** reads EDGAR's daily form index for the last 7 days. That index lists every Form 4 filed across the whole market, about 500 a day. Each new filing is fetched (under 10 requests a second, with a contact User-Agent, as SEC requires) and its ownership XML is parsed. Every filing is stored in its own transaction, so a run that stops can be resumed by the next one.
2. **Qualifying purchases** are transaction code `P` (open-market purchase) on common stock, at or above the minimum value. Optionally, Rule 10b5-1 planned trades are excluded. Rows replaced by a Form 4/A amendment are ignored, and joint filings count once.
3. **A cluster** is at least *N* distinct insiders (default 3) buying within a *W*-day calendar window (default 10). Overlapping windows merge into one episode, and the strongest window is kept and given a score from 0 to 100.
4. **Reconciliation** with stored clusters:
   - A cluster that grows (more insiders) alerts again.
   - A dismissed cluster stays dismissed.
   - A cluster that no longer meets the rule after a settings change is marked expired.
   - Demo data never reaches SNS.

## Filing text

After each Form 4 run, the same Lambda collects the text around every active cluster, ready for search:

- **What:** footnotes and remarks from purchase Form 4s, plus the company's 8-K (with its press release exhibits), 10-Q and 10-K filings, amendments included, from 180 days before the cluster to 30 days after it.
- **How:** text is split by SEC item heading into passages of up to 2,000 characters. Each passage links back to its SEC source and gets a PostgreSQL full-text index.
- **Embeddings:** set `EMBEDDING_MODEL_ID` to add vectors from Amazon Titan on Bedrock, stored with pgvector. Without it, text is stored for keyword search only.

To add footnotes to cluster filings stored by an earlier version, run `python -m app.backfill` once.

## Filing search

`app/retrieval.py` searches one company's stored text in three ways: by meaning (pgvector), by keywords (PostgreSQL full-text search), or both, merged with reciprocal rank fusion. There is no API route or screen for it yet.

`python -m evals.retrieval --local` measures it with 30 questions about 10 short, fictional filings. "Different words" means the question avoids the wording of the filing.

| Method | Questions | n | recall@1 | recall@5 | MRR |
|---|---|---|---|---|---|
| keyword | all | 30 | 57% | 60% | 0.58 |
| keyword | same words | 14 | 93% | 100% | 0.96 |
| keyword | different words | 16 | 25% | 25% | 0.25 |
| **vector** | all | 30 | **87%** | **97%** | **0.91** |
| vector | same words | 14 | 100% | 100% | 1.00 |
| vector | different words | 16 | 75% | 94% | 0.83 |
| hybrid | all | 30 | 70% | 97% | 0.79 |
| hybrid | same words | 14 | 100% | 100% | 1.00 |
| hybrid | different words | 16 | 44% | 94% | 0.61 |

**Search by meaning is the default** because it ranked best. Merging gives keyword matches an equal vote, which hurts when the question shares only common words with the wrong passage. Search switches to hybrid while some passages have no vector yet, and to keywords when no embedding model is available. The result always says which method ran.

**Limits of these numbers:** the filings are fictional, short and written together with the questions, so they compare methods and do not predict results on real filings. They use a free local model (`mxbai-embed-large-v1`), not the Titan model used in AWS. Real filings are longer and use more exact names and codes, where keywords may help more, so measure again before relying on this choice.

## Layout

| Path | |
|---|---|
| `backend/` | Python 3.12: FastAPI, psycopg 3, httpx, defusedxml, PyJWT. `app/schema.sql` is the database. |
| `frontend/` | Vite, React 19, TypeScript, Tailwind 4, and Cognito SRP sign-in. |
| `infra/` | AWS SAM template and the [deploy guide](infra/README.md). |

## Run locally

You need PostgreSQL 15 or later with the [pgvector](https://github.com/pgvector/pgvector) extension, Python 3.12 or later, and Node 20 or later.

```bash
# backend
cd backend
python -m venv .venv && . .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                               # set DATABASE_URL and SEC_USER_AGENT
python -m app.migrate
AUTH_MODE=disabled DEMO_AUTOSEED=true uvicorn app.main:app --reload

# frontend (second terminal)
cd frontend
npm install
VITE_AUTH_MODE=disabled npm run dev                # http://localhost:5173
```

`AUTH_MODE=disabled` is for local development only. The backend raises an error on its first request if it is set while `ENVIRONMENT=production`.

The demo dataset uses four fictional companies (tickers `DEMOA` to `DEMOD`, marked "(demo)"). It never mixes with real issuers, and removing it does not touch live data or alerts.

## Tests

```bash
cd backend
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/clusterradar_test pytest
ruff check . && ruff format --check .

cd ../frontend
npm run lint && npm run typecheck && npm run build
```

The backend suite covers Form 4 parsing (including amendments, 10b5-1 plans and unsafe XML), the detection rule, Cognito token checks, and the database pipeline from ingestion to alerts. The tests that need a database are skipped when `TEST_DATABASE_URL` is not set.

## Limitations

- Form 4 is filed up to two business days after a trade, so a cluster shows up when the last filing lands, not when the trades happen.
- The ticker comes from the filing's `issuerTradingSymbol`, so it can be missing or out of date.
- This is a screening tool, not investment advice.
