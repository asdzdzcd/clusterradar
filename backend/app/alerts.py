"""Alert delivery through Amazon SNS. Every alert is also stored for the dashboard."""

from __future__ import annotations

from dataclasses import dataclass

from .config import get_settings


@dataclass(frozen=True)
class Delivery:
    status: str  # sent | skipped | failed
    destination: str | None
    error: str | None = None


def sns_configured() -> bool:
    settings = get_settings()
    return bool(settings.sns_topic_arn and settings.aws_region)


def _sns_client():
    import boto3

    return boto3.client("sns", region_name=get_settings().aws_region)


def publish(subject: str, message: str) -> Delivery:
    settings = get_settings()
    if not sns_configured():
        return Delivery("skipped", None, "SNS_TOPIC_ARN and AWS_REGION are not configured")
    try:
        _sns_client().publish(TopicArn=settings.sns_topic_arn, Subject=subject[:100], Message=message)
    except Exception as exc:  # boto3 raises many error types; record any of them on the alert
        return Delivery("failed", settings.sns_topic_arn, str(exc)[:500])
    return Delivery("sent", settings.sns_topic_arn)


def subscribe_email(email: str) -> str:
    """Subscribe an address to the alert topic. SNS emails a confirmation link first."""
    if not sns_configured():
        return "SNS is not configured, so the address was saved but not subscribed."
    _sns_client().subscribe(
        TopicArn=get_settings().sns_topic_arn, Protocol="email", Endpoint=email, ReturnSubscriptionArn=False
    )
    return f"SNS sent a confirmation email to {email}. Alerts start once it is confirmed."


def format_money(value: float) -> str:
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    return f"${value:,.0f}"


def cluster_subject(ticker: str, company_name: str, insider_count: int, total_value: float) -> str:
    label = ticker or company_name
    return f"Cluster buy: {label} - {insider_count} insiders, {format_money(total_value)}"


def cluster_body(
    *,
    ticker: str,
    company_name: str,
    insider_count: int,
    transaction_count: int,
    total_value: float,
    window_start: str,
    window_end: str,
) -> str:
    label = f"{company_name} ({ticker})" if ticker else company_name
    return "\n".join(
        [
            f"{label} triggered the insider cluster-buy rule.",
            "",
            f"{insider_count} distinct insiders made {transaction_count} open-market purchases.",
            f"Window: {window_start} to {window_end}.",
            f"Aggregate purchase value: ${total_value:,.0f}.",
            "",
            "This is a research signal, not investment advice. Review the Form 4 filings before acting.",
        ]
    )
