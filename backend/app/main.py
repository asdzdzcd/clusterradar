"""ClusterRadar REST API (FastAPI). Run locally: `uvicorn app.main:app --reload`."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from . import alerts, demo
from .auth import require_user
from .config import get_settings
from .dashboard import cluster_detail, dashboard, to_json
from .db import connect
from .ingestion import create_run, run_detection
from .settings_store import to_api, update_settings

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="ClusterRadar API", version="2.0.0", description="Insider cluster-buy detection from SEC Form 4 filings"
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_settings().cors_origins),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

protected = [Depends(require_user)]


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    min_insiders: int | None = Field(default=None, ge=2, le=10, alias="minInsiders")
    window_days: int | None = Field(default=None, ge=2, le=60, alias="windowDays")
    lookback_days: int | None = Field(default=None, ge=30, le=730, alias="lookbackDays")
    min_transaction_value: int | None = Field(default=None, ge=0, le=1_000_000_000, alias="minTransactionValue")
    exclude_planned_trades: bool | None = Field(default=None, alias="excludePlannedTrades")
    alert_email: EmailStr | None = Field(default=None, alias="alertEmail")
    alerts_enabled: bool | None = Field(default=None, alias="alertsEnabled")
    clear_alert_email: bool = Field(default=False, alias="clearAlertEmail")


class ClusterStatusUpdate(BaseModel):
    status: str = Field(pattern="^(active|dismissed)$")


def _valid_uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found") from exc


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        with connect() as connection:
            connection.execute("select 1")
    except Exception as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Database unavailable") from exc
    return {"ok": True}


@app.get("/api/me")
def me(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return {"email": user.get("email"), "sub": user.get("sub")}


@app.get("/api/dashboard", dependencies=protected)
def get_dashboard(days: int = Query(default=90, ge=7, le=365)) -> dict[str, Any]:
    with connect() as connection:
        if get_settings().demo_autoseed:
            demo.ensure_seeded(connection)
        return dashboard(connection, days)


@app.get("/api/clusters/{cluster_id}", dependencies=protected)
def get_cluster(cluster_id: str) -> dict[str, Any]:
    with connect() as connection:
        detail = cluster_detail(connection, _valid_uuid(cluster_id))
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found")
    return detail


@app.patch("/api/clusters/{cluster_id}", dependencies=protected)
def set_cluster_status(cluster_id: str, update: ClusterStatusUpdate) -> dict[str, bool]:
    with connect() as connection:
        row = connection.execute(
            "update clusters set status = %s where id = %s and status <> 'expired' returning id",
            (update.status, _valid_uuid(cluster_id)),
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found")
    return {"ok": True}


@app.put("/api/settings", dependencies=protected)
def put_settings(update: SettingsUpdate) -> dict[str, Any]:
    changes = update.model_dump(exclude_none=True, exclude={"clear_alert_email"})
    if update.clear_alert_email:
        changes["alert_email"] = None
    message = None
    with connect() as connection:
        previous = connection.execute("select alert_email from radar_settings where id = 'default'").fetchone()
        row = update_settings(connection, changes)
        if update.alert_email and update.alert_email != (previous or {}).get("alert_email"):
            message = alerts.subscribe_email(update.alert_email)
        detection = run_detection(connection, create_alerts=False)
    return {"settings": to_api(row), "detection": detection, "message": message}


def _run_ingest_locally(run_id: str) -> None:
    from .handlers import run_ingestion

    run_ingestion(run_id=run_id)


@app.post("/api/ingest", dependencies=protected, status_code=status.HTTP_202_ACCEPTED)
def start_ingest(background: BackgroundTasks) -> dict[str, str]:
    """Start a sync. In AWS the ingest Lambda runs it asynchronously (API Gateway would
    time out after 30 s); locally it runs as a background task. Poll /api/dashboard."""
    with connect() as connection:
        run_id = create_run(connection, "manual")
    function_name = get_settings().ingest_function_name
    if function_name:
        import boto3

        boto3.client("lambda").invoke(
            FunctionName=function_name, InvocationType="Event", Payload=json.dumps({"runId": run_id}).encode()
        )
    else:
        background.add_task(_run_ingest_locally, run_id)
    return {"runId": run_id, "status": "queued"}


@app.post("/api/alerts/test", dependencies=protected)
def test_alert() -> dict[str, Any]:
    subject = "Test alert - ClusterRadar is connected"
    body = "This is a test alert from your insider cluster-buy radar."
    delivery = alerts.publish(subject, body)
    channel = "in-app" if delivery.status == "skipped" else "sns"
    status_value = "delivered" if delivery.status == "skipped" else delivery.status
    with connect() as connection:
        row = connection.execute(
            """insert into alerts (channel, status, destination, subject, body, error, sent_at)
               values (%s, %s, %s, %s, %s, %s, case when %s in ('delivered', 'sent') then now() end)
               returning id::text as id, cluster_id as "clusterId", channel, status, destination,
                         subject, body, error, created_at as "createdAt", sent_at as "sentAt" """,
            (
                channel,
                status_value,
                delivery.destination or "Dashboard",
                subject,
                body,
                None if delivery.status == "skipped" else delivery.error,
                status_value,
            ),
        ).fetchone()
    return to_json(row)


@app.post("/api/demo", dependencies=protected)
def reset_demo() -> dict[str, int]:
    with connect() as connection:
        demo.clear(connection)
        return demo.seed(connection)


@app.delete("/api/demo", dependencies=protected)
def clear_demo() -> dict[str, bool]:
    with connect() as connection:
        demo.clear(connection)
    return {"ok": True}
