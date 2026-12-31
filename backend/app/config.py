"""Runtime configuration, read once from environment variables."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    sec_user_agent: str
    auth_mode: str  # "cognito" (default) or "disabled" (local development only)
    environment: str
    cognito_region: str
    cognito_user_pool_id: str
    cognito_client_id: str
    sns_topic_arn: str
    aws_region: str
    ingest_function_name: str  # set in AWS: manual syncs invoke the ingest Lambda asynchronously
    cors_origins: tuple[str, ...]
    max_filings_per_run: int
    backfill_days: int
    demo_autoseed: bool
    embedding_model_id: str  # empty: store text without vectors
    embedding_region: str
    max_documents_per_run: int
    ask_enabled: bool  # questions are billed per use, so they are off by default
    ask_function_name: str  # set in AWS: questions run in their own Lambda
    ask_model: str
    ask_effort: str
    ask_daily_limit: int  # per user, over 24 hours
    anthropic_secret_arn: str

    def anthropic_api_key(self) -> str:
        """The key from Secrets Manager. Empty when no secret is configured (local development)."""
        if not self.anthropic_secret_arn:
            return ""
        import boto3

        client = boto3.client("secretsmanager")
        return client.get_secret_value(SecretId=self.anthropic_secret_arn)["SecretString"].strip()


def _database_url_from_secret(secret_arn: str) -> str:
    """Build a connection string from the RDS-managed secret (used in AWS)."""
    import boto3

    client = boto3.client("secretsmanager")
    secret = json.loads(client.get_secret_value(SecretId=secret_arn)["SecretString"])
    host = os.environ["DB_HOST"]
    port = os.environ.get("DB_PORT", "5432")
    name = os.environ.get("DB_NAME", "clusterradar")
    return f"postgresql://{secret['username']}:{secret['password']}@{host}:{port}/{name}?sslmode=require"


@lru_cache
def get_settings() -> Settings:
    secret_arn = os.environ.get("DB_SECRET_ARN", "")
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url and secret_arn:
        database_url = _database_url_from_secret(secret_arn)

    environment = os.environ.get("ENVIRONMENT", "development")
    auth_mode = os.environ.get("AUTH_MODE", "cognito")
    if auth_mode == "disabled" and environment == "production":
        raise RuntimeError("AUTH_MODE=disabled is not allowed when ENVIRONMENT=production")

    return Settings(
        database_url=database_url,
        sec_user_agent=os.environ.get("SEC_USER_AGENT", ""),
        auth_mode=auth_mode,
        environment=environment,
        cognito_region=os.environ.get("COGNITO_REGION", os.environ.get("AWS_REGION", "")),
        cognito_user_pool_id=os.environ.get("COGNITO_USER_POOL_ID", ""),
        cognito_client_id=os.environ.get("COGNITO_CLIENT_ID", ""),
        sns_topic_arn=os.environ.get("SNS_TOPIC_ARN", ""),
        aws_region=os.environ.get("AWS_REGION", ""),
        ingest_function_name=os.environ.get("INGEST_FUNCTION_NAME", ""),
        cors_origins=tuple(
            origin.strip()
            for origin in os.environ.get("CORS_ORIGINS", "http://localhost:5173").split(",")
            if origin.strip()
        ),
        max_filings_per_run=int(os.environ.get("MAX_FILINGS_PER_RUN", "600")),
        backfill_days=int(os.environ.get("BACKFILL_DAYS", "7")),
        demo_autoseed=os.environ.get("DEMO_AUTOSEED", "true").lower() == "true",
        embedding_model_id=os.environ.get("EMBEDDING_MODEL_ID", ""),
        embedding_region=os.environ.get("EMBEDDING_REGION", ""),
        max_documents_per_run=int(os.environ.get("MAX_DOCUMENTS_PER_RUN", "40")),
        ask_enabled=os.environ.get("ASK_ENABLED", "false").lower() == "true",
        ask_function_name=os.environ.get("ASK_FUNCTION_NAME", ""),
        ask_model=os.environ.get("ASK_MODEL", "claude-opus-5-6"),
        ask_effort=os.environ.get("ASK_EFFORT", "medium"),
        ask_daily_limit=int(os.environ.get("ASK_DAILY_LIMIT", "20")),
        anthropic_secret_arn=os.environ.get("ANTHROPIC_SECRET_ARN", ""),
    )
