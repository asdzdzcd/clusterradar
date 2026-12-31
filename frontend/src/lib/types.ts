// Response shapes of the FastAPI backend (backend/app/dashboard.py).

export interface ClusterMemberView {
  id: string;
  insiderId: string;
  name: string;
  officerTitle: string | null;
  isDirector: boolean;
  isOfficer: boolean;
  transactionCount: number;
  totalValue: number;
}

export interface ClusterView {
  id: string;
  companyId: string;
  ticker: string;
  companyName: string;
  cik: string;
  windowStart: string;
  windowEnd: string;
  insiderCount: number;
  transactionCount: number;
  totalValue: number;
  totalShares: number;
  score: number;
  status: "active" | "dismissed" | "expired";
  ruleVersion: string;
  isDemo: boolean;
  firstDetectedAt: string;
  lastEvaluatedAt: string;
  alertedAt: string | null;
  members: ClusterMemberView[];
}

export interface TransactionView {
  id: string;
  companyId: string;
  ticker: string;
  companyName: string;
  insiderId: string;
  insiderName: string;
  officerTitle: string | null;
  transactionDate: string;
  transactionCode: string;
  acquiredDisposed: string;
  securityTitle: string;
  shares: number;
  price: number | null;
  value: number | null;
  sharesOwnedAfter: number | null;
  isDirector: boolean;
  isOfficer: boolean;
  isDerivative: boolean;
  plannedTrade: boolean;
  superseded: boolean;
  accessionNumber: string;
  sourceUrl: string | null;
}

export interface FilingView {
  id: string;
  accessionNumber: string;
  ticker: string;
  companyName: string;
  formType: string;
  filedAt: string;
  periodOfReport: string | null;
  sourceUrl: string | null;
  source: "edgar" | "demo";
  transactionCount: number;
}

export interface IngestionRunView {
  id: string;
  trigger: "schedule" | "manual";
  status: "queued" | "running" | "success" | "partial" | "failed" | "skipped";
  startedAt: string;
  finishedAt: string | null;
  daysScanned: number;
  filingsSeen: number;
  filingsIngested: number;
  transactionsInserted: number;
  clustersDetected: number;
  errorMessage: string | null;
}

export interface AlertView {
  id: string;
  clusterId: string | null;
  channel: "in-app" | "sns";
  status: "delivered" | "sent" | "skipped" | "failed";
  destination: string | null;
  subject: string;
  body: string;
  error: string | null;
  createdAt: string;
  sentAt: string | null;
}

export interface DashboardStats {
  activeClusters: number;
  trackedCompanies: number;
  insidersBuying30d: number;
  purchaseVolume30d: number;
  purchaseCount30d: number;
  filingsProcessed: number;
  newClusters7d: number;
}

export interface DashboardSettings {
  minInsiders: number;
  windowDays: number;
  lookbackDays: number;
  minTransactionValue: number;
  excludePlannedTrades: boolean;
  alertEmail: string | null;
  alertsEnabled: boolean;
}

export interface DashboardData {
  stats: DashboardStats;
  clusters: ClusterView[];
  recentTransactions: TransactionView[];
  recentFilings: FilingView[];
  runs: IngestionRunView[];
  alerts: AlertView[];
  settings: DashboardSettings;
  hasDemoData: boolean;
  hasLiveData: boolean;
}

export interface ClusterDetail extends ClusterView {
  transactions: TransactionView[];
}

// Question shapes (backend/app/questions.py).

export interface QuestionStep {
  tool: string;
  input: { query?: string; section?: string; insider_name?: string };
  results: number;
  failed: boolean;
  durationMs: number;
}

export interface Citation {
  number: number;
  title: string;
  url: string | null;
  quote: string;
}

export interface QuestionView {
  id: string;
  clusterId: string | null;
  question: string;
  status: "queued" | "running" | "answered" | "failed";
  answer: { text: string; citations: number[] }[] | null;
  citations: Citation[] | null;
  error: string | null;
  steps: QuestionStep[];
  createdAt: string;
}

export interface ClusterQuestions {
  enabled: boolean;
  remaining: number;
  questions: QuestionView[];
}
