"""Cluster rule: N+ distinct insiders making open-market purchases within a W-day window.

Pure functions with no database access, so the rule is easy to test and explain.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from math import log10


@dataclass(frozen=True)
class RuleSettings:
    min_insiders: int = 3
    window_days: int = 10
    lookback_days: int = 180
    min_transaction_value: float = 10_000
    exclude_planned_trades: bool = True

    @property
    def version(self) -> str:
        planned = ";excl-10b5-1" if self.exclude_planned_trades else ""
        return (
            f"distinct-insiders>={self.min_insiders};window={self.window_days}d;"
            f"min-value={self.min_transaction_value:g};code=P;non-derivative{planned}"
        )


@dataclass(frozen=True)
class Purchase:
    id: str
    company_id: str
    insider_id: str
    insider_name: str
    transaction_date: date
    transaction_code: str
    acquired_disposed: str
    shares: float
    price: float | None
    value: float | None
    is_derivative: bool = False
    is_director: bool = False
    is_officer: bool = False
    officer_title: str | None = None
    planned_trade: bool = False
    superseded: bool = False


@dataclass
class ClusterMember:
    insider_id: str
    name: str
    officer_title: str | None
    is_director: bool
    is_officer: bool
    transaction_count: int
    total_value: float
    transaction_ids: list[str] = field(default_factory=list)


@dataclass
class DetectedCluster:
    company_id: str
    cluster_key: str
    window_start: date
    window_end: date
    insider_count: int
    transaction_count: int
    total_value: float
    total_shares: float
    score: int
    rule_version: str
    members: list[ClusterMember]
    transaction_ids: list[str]


def purchase_value(purchase: Purchase) -> float:
    if purchase.value is not None:
        return purchase.value
    return purchase.shares * (purchase.price or 0)


def is_open_market_purchase(purchase: Purchase, settings: RuleSettings) -> bool:
    """Code P, acquired, common stock, with a real price. Everything else is excluded:
    sales (S), awards (A), option exercises (M/X), tax withholding (F), gifts (G)."""
    if purchase.transaction_code.upper() != "P" or purchase.acquired_disposed.upper() != "A":
        return False
    if purchase.is_derivative or purchase.superseded or purchase.shares <= 0:
        return False
    if settings.exclude_planned_trades and purchase.planned_trade:
        return False
    return (purchase.price or 0) > 0 and purchase_value(purchase) > 0


def score_cluster(purchases: list[Purchase], insider_count: int, start: date, end: date) -> int:
    """0-100: more insiders, more money, a tighter window and senior buyers score higher."""
    total_value = sum(purchase_value(purchase) for purchase in purchases)
    window_length = (end - start).days + 1
    score = 35.0
    score += min(20, max(0, insider_count - 3) * 7 + (8 if insider_count >= 3 else 0))
    score += min(25, log10(max(1, total_value / 10_000)) * 8)
    score += round((1 - (window_length - 1) / 30) * 10)
    if any(purchase.is_officer for purchase in purchases):
        score += 7
    if any(purchase.is_director for purchase in purchases):
        score += 3
    return max(0, min(100, round(score)))


def _build_cluster(company_id: str, purchases: list[Purchase], settings: RuleSettings) -> DetectedCluster:
    members: dict[str, ClusterMember] = {}
    for purchase in purchases:
        value = purchase_value(purchase)
        member = members.get(purchase.insider_id)
        if member is None:
            members[purchase.insider_id] = ClusterMember(
                insider_id=purchase.insider_id,
                name=purchase.insider_name,
                officer_title=purchase.officer_title,
                is_director=purchase.is_director,
                is_officer=purchase.is_officer,
                transaction_count=1,
                total_value=value,
                transaction_ids=[purchase.id],
            )
        else:
            member.transaction_count += 1
            member.total_value += value
            member.transaction_ids.append(purchase.id)
            member.is_director = member.is_director or purchase.is_director
            member.is_officer = member.is_officer or purchase.is_officer
            member.officer_title = member.officer_title or purchase.officer_title

    start = min(purchase.transaction_date for purchase in purchases)
    end = max(purchase.transaction_date for purchase in purchases)
    ordered = sorted(members.values(), key=lambda member: (-member.total_value, member.name))
    return DetectedCluster(
        company_id=company_id,
        cluster_key=f"{company_id}:{start.isoformat()}:{end.isoformat()}",
        window_start=start,
        window_end=end,
        insider_count=len(ordered),
        transaction_count=len(purchases),
        total_value=round(sum(purchase_value(purchase) for purchase in purchases), 2),
        total_shares=round(sum(purchase.shares for purchase in purchases), 4),
        score=score_cluster(purchases, len(ordered), start, end),
        rule_version=settings.version,
        members=ordered,
        transaction_ids=sorted(purchase.id for purchase in purchases),
    )


def detect_clusters(purchases: Iterable[Purchase], settings: RuleSettings = RuleSettings()) -> list[DetectedCluster]:
    """Slide a `window_days` calendar window over each company's purchases.

    Every window holding purchases from `min_insiders`+ distinct insiders is a
    candidate. Overlapping candidates are one buying episode, so each episode
    yields only its strongest window: one alert per episode, not one per filing.
    """
    eligible = sorted(
        (
            purchase
            for purchase in purchases
            if is_open_market_purchase(purchase, settings)
            and purchase_value(purchase) >= settings.min_transaction_value
        ),
        key=lambda purchase: (purchase.company_id, purchase.transaction_date, purchase.id),
    )
    by_company: dict[str, list[Purchase]] = {}
    for purchase in eligible:
        by_company.setdefault(purchase.company_id, []).append(purchase)

    detected: list[DetectedCluster] = []
    for company_id, company_purchases in by_company.items():
        # (start, end, insider_count, total_value, purchases)
        candidates: list[tuple[date, date, int, float, list[Purchase]]] = []
        left = 0
        for right, purchase in enumerate(company_purchases):
            end = purchase.transaction_date
            # Day 0 to day window_days-1 is inside: a 10-day window spans Jan 1-Jan 10.
            while (end - company_purchases[left].transaction_date).days >= settings.window_days:
                left += 1
            window = company_purchases[left : right + 1]
            insider_count = len({item.insider_id for item in window})
            if insider_count >= settings.min_insiders:
                candidates.append(
                    (window[0].transaction_date, end, insider_count, sum(map(purchase_value, window)), window)
                )

        # Candidates arrive sorted by end date, so overlapping ones are adjacent runs.
        episodes: list[list[tuple[date, date, int, float, list[Purchase]]]] = []
        for candidate in candidates:
            if episodes and candidate[0] <= max(item[1] for item in episodes[-1]):
                episodes[-1].append(candidate)
            else:
                episodes.append([candidate])

        for episode in episodes:
            best = min(
                episode,
                key=lambda item: (-item[2], (item[1] - item[0]).days, -item[3], item[1]),
            )
            detected.append(_build_cluster(company_id, best[4], settings))

    return sorted(detected, key=lambda cluster: (cluster.window_end, cluster.score), reverse=True)
