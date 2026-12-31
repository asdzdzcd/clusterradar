# Deploying ClusterRadar to AWS

`template.yaml` is an AWS SAM template. It creates:

| Resource | What it does |
|---|---|
| RDS PostgreSQL 17 (db.t4g.micro, encrypted, private) | All data. The master password is generated and rotated by Secrets Manager. |
| Lambda `clusterradar-api` + HTTP API | FastAPI through Mangum. Every route except `/api/health` needs a Cognito ID token. |
| Lambda `clusterradar-ingest` | Runs every 30 minutes (EventBridge Scheduler). Reads the EDGAR daily index and resumes where the last run stopped. Concurrency 1. |
| Lambda `clusterradar-ask` (optional) | Answers questions about clusters with Claude. Created only when you set `AnthropicSecretArn`. |
| Lambda `clusterradar-migrate` | Applies `backend/app/schema.sql`. Invoke after each deploy. |
| Cognito user pool | Analyst sign-in. Admin-created users only, so nobody can sign up on their own. |
| SNS topic | Cluster alerts by email. It also receives the CloudWatch alarms for errors in the ingest and ask functions. |

## Before you start

- AWS CLI v2, SAM CLI and Docker (the functions are container images).
- A VPC with **two private subnets in different AZs that route to a NAT gateway**. The functions need outbound internet for SEC EDGAR, Secrets Manager and SNS. A NAT gateway costs about $32 a month, plus RDS at about $13 a month. Everything else stays within the free tier at this volume.
- A contact email for the SEC User-Agent. SEC blocks requests without one.

## Deploy

```bash
cd infra
sam build
sam deploy --guided \
  --parameter-overrides \
    VpcId=vpc-0123 \
    PrivateSubnetIds=subnet-aaa,subnet-bbb \
    SecUserAgent="ClusterRadar/1.0 (you@example.com)" \
    FrontendOrigin=https://main.d1234.amplifyapp.com \
    AlertEmail=you@example.com
```

Create the tables, then create an analyst account (Cognito emails a temporary password; the sign-in screen asks for a new one):

```bash
aws lambda invoke --function-name clusterradar-migrate /dev/stdout
aws cognito-idp admin-create-user --user-pool-id <CognitoUserPoolId> \
  --username analyst@example.com --user-attributes Name=email,Value=analyst@example.com Name=email_verified,Value=true
```

If you set `AlertEmail`, SNS sends a confirmation email. Alerts are only delivered after you confirm it.

## Semantic search (optional)

By default filing text is stored for keyword search only. To add vectors, deploy with `EmbeddingModelId=amazon.titan-embed-text-v2:0`. Bedrock bills per token. Mumbai (`ap-south-1`) offers this model; if your region does not, also set `EmbeddingRegion`.

After upgrading from a version without filing text, run the migrate function first, then add footnotes to the cluster filings already stored:

```bash
aws lambda invoke --function-name clusterradar-ingest --cli-binary-format raw-in-base64-out \
  --cli-read-timeout 900 --payload '{"task":"backfill"}' /dev/stdout
```

## Questions about clusters (optional)

Each question is billed by the Claude API, so set a monthly spend limit in the Claude Console first. Then:

1. Create an API key in the Console and store it as **plain text** in Secrets Manager. Using the AWS website keeps the key out of your shell history.
2. Deploy with `AnthropicSecretArn=<the secret's ARN>`. `AskDailyLimit` sets how many questions each user gets in 24 hours (default 20).
3. Invoke `clusterradar-migrate` to add the tables.

The question and the filing passages it needs are sent to Anthropic. The default model, Claude Opus 5.6, requires 30-day data retention.

## Frontend (Amplify Hosting)

Connect the repository in Amplify Hosting with app root `frontend`, build command `npm ci && npm run build` and output directory `dist`. Set these environment variables from the stack outputs:

```
VITE_AUTH_MODE=cognito
VITE_API_BASE_URL=<ApiUrl>
VITE_COGNITO_REGION=<region>
VITE_COGNITO_USER_POOL_ID=<CognitoUserPoolId>
VITE_COGNITO_CLIENT_ID=<CognitoUserPoolClientId>
```

`FrontendOrigin` must match the Amplify URL exactly, because it controls CORS.

## Operating it

- Start a sync by hand: use **Sync EDGAR** in the dashboard, or run `aws lambda invoke --function-name clusterradar-ingest /dev/stdout`.
- Logs are in CloudWatch under `/aws/lambda/clusterradar-*`. Each run is also stored in `ingestion_runs`, and filings that failed to parse are in `filing_errors` (up to 3 retries each).
- To tear down: the database has deletion protection and is kept as a snapshot. Turn protection off first if you really want it gone.
