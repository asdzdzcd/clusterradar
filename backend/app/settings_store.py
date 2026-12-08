"""Rule and alert settings, stored in the single-row radar_settings table."""

from __future__ import annotations

from typing import Any

import psycopg

from .detection import RuleSettings

EDITABLE_FIELDS = (
    "min_insiders",
    "window_days",
    "lookback_days",
    "min_transaction_value",
    "exclude_planned_trades",
    "alert_email",
    "alerts_enabled",
)


def get_settings_row(connection: psycopg.Connection) -> dict[str, Any]:
    connection.execute("insert into radar_settings (id) values ('default') on conflict do nothing")
    row = connection.execute("select * from radar_settings where id = 'default'").fetchone()
    assert row is not None
    return row


def rule_settings(connection: psycopg.Connection) -> RuleSettings:
    row = get_settings_row(connection)
    return RuleSettings(
        min_insiders=row["min_insiders"],
        window_days=row["window_days"],
        lookback_days=row["lookback_days"],
        min_transaction_value=float(row["min_transaction_value"]),
        exclude_planned_trades=row["exclude_planned_trades"],
    )


def update_settings(connection: psycopg.Connection, changes: dict[str, Any]) -> dict[str, Any]:
    columns = [key for key in EDITABLE_FIELDS if key in changes]
    if columns:
        assignments = ", ".join(f"{column} = %({column})s" for column in columns)
        # Column names come from the EDITABLE_FIELDS allow-list, never from the request.
        connection.execute(
            f"update radar_settings set {assignments}, updated_at = now() where id = 'default'",
            {column: changes[column] for column in columns},
        )
    return get_settings_row(connection)


def to_api(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "minInsiders": row["min_insiders"],
        "windowDays": row["window_days"],
        "lookbackDays": row["lookback_days"],
        "minTransactionValue": row["min_transaction_value"],
        "excludePlannedTrades": row["exclude_planned_trades"],
        "alertEmail": row["alert_email"],
        "alertsEnabled": row["alerts_enabled"],
    }
