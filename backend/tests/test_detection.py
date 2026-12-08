from datetime import date
from itertools import count

from app.detection import Purchase, RuleSettings, detect_clusters

RULES = RuleSettings()
_ids = count(1)


def buy(insider: str, day: str, company: str = "c1", **overrides) -> Purchase:
    n = next(_ids)
    values = dict(
        id=f"t{n:04d}",
        company_id=company,
        insider_id=insider,
        insider_name=f"Insider {insider}",
        transaction_date=date.fromisoformat(day),
        transaction_code="P",
        acquired_disposed="A",
        shares=1000,
        price=100.0,
        value=100_000.0,
        is_officer=True,
    )
    values.update(overrides)
    return Purchase(**values)


def test_three_distinct_insiders_inside_ten_days_is_a_cluster():
    [cluster] = detect_clusters([buy("a", "2026-01-01"), buy("b", "2026-01-05"), buy("c", "2026-01-10")], RULES)
    assert cluster.insider_count == 3 and cluster.transaction_count == 3
    assert (cluster.window_start, cluster.window_end) == (date(2026, 1, 1), date(2026, 1, 10))
    assert cluster.total_value == 300_000
    assert "distinct-insiders>=3" in cluster.rule_version


def test_day_eleven_is_outside_a_ten_day_window():
    assert detect_clusters([buy("a", "2026-01-01"), buy("b", "2026-01-05"), buy("c", "2026-01-11")], RULES) == []


def test_one_insider_buying_repeatedly_is_not_a_cluster():
    assert detect_clusters([buy("a", "2026-01-01"), buy("a", "2026-01-02"), buy("a", "2026-01-03")], RULES) == []


def test_two_insiders_is_not_enough():
    assert detect_clusters([buy("a", "2026-01-01"), buy("b", "2026-01-02")], RULES) == []


def test_only_open_market_purchases_count():
    purchases = [
        buy("a", "2026-01-01"),
        buy("b", "2026-01-02"),
        buy("c", "2026-01-03", transaction_code="S", acquired_disposed="D"),
        buy("d", "2026-01-03", is_derivative=True),
        buy("e", "2026-01-03", transaction_code="A", price=0, value=0),
        buy("f", "2026-01-03", value=9_999),  # below the minimum value
        buy("g", "2026-01-03", superseded=True),  # replaced by a Form 4/A
        buy("h", "2026-01-03", planned_trade=True),  # Rule 10b5-1 plan
    ]
    assert detect_clusters(purchases, RULES) == []


def test_planned_trades_count_when_the_setting_allows_them():
    purchases = [buy("a", "2026-01-01"), buy("b", "2026-01-02"), buy("c", "2026-01-03", planned_trade=True)]
    assert len(detect_clusters(purchases, RuleSettings(exclude_planned_trades=False))) == 1


def test_overlapping_windows_are_one_episode():
    purchases = [buy(insider, f"2026-01-0{day}") for insider, day in zip("abcd", (1, 3, 5, 7), strict=True)]
    [cluster] = detect_clusters(purchases, RULES)
    assert cluster.insider_count == 4
    assert (cluster.window_start, cluster.window_end) == (date(2026, 1, 1), date(2026, 1, 7))


def test_separate_episodes_and_companies_stay_separate():
    purchases = [
        buy("a", "2026-01-01"),
        buy("b", "2026-01-03"),
        buy("c", "2026-01-05"),
        buy("d", "2026-02-01"),
        buy("e", "2026-02-03"),
        buy("f", "2026-02-05"),
        buy("x", "2026-01-01", company="c2"),
        buy("y", "2026-01-02", company="c2"),
    ]
    clusters = detect_clusters(purchases, RULES)
    assert [(cluster.company_id, cluster.window_start.month) for cluster in clusters] == [("c1", 2), ("c1", 1)]


def test_score_is_bounded_and_rewards_size():
    small = detect_clusters([buy(i, "2026-01-01", value=20_000) for i in "abc"], RULES)[0].score
    large = detect_clusters([buy(i, "2026-01-01", value=5_000_000) for i in "abcde"], RULES)[0].score
    assert 0 <= small < large <= 100
