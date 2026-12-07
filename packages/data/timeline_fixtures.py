"""A reproducible 42-day calendar with varied user activity and labeled outcomes."""

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from random import Random

from psycopg import Connection

from packages.data.fixtures import ACTIVE_KINDS, RawEvent, SampleDay, populate_days

START_DAY = date(2026, 10, 26)
SEED = 20261206
DAYS = 42
BASELINE_DAYS = 7
FORMAT_VERSION = 2
USER_POOL = frozenset(range(1, 251))

# Offsets from START_DAY; the first seven days provide a clean baseline.
CASES_BY_OFFSET = {
    9: "late-arrival",              # 2026-11-04
    11: "near-threshold-drop",      # 2026-11-06
    14: "filter-loss",              # 2026-11-09
    15: "below-alert-band",         # 2026-11-10
    17: "report-mismatch",          # 2026-11-12
    21: "filter-loss-no-rule",      # 2026-11-16
    24: "activity-drop",            # 2026-11-19
    28: "missing-report",           # 2026-11-23
    31: "report-mismatch",          # 2026-11-26, incomplete history
    38: "republished",              # 2026-12-03
    41: "filter-loss",              # 2026-12-06
}
FINDINGS = {
    "late-arrival": "late_arrival",
    "filter-loss": "cleaning_rule_misfilter",
    "report-mismatch": "report_mismatch",
    "filter-loss-no-rule": "transform_loss",
    "activity-drop": "raw_activity_drop",
    "near-threshold-drop": "raw_activity_drop",
    "below-alert-band": "no_anomaly",
    "missing-report": "missing_report",
}
LOSS_CASES = {"late-arrival", "filter-loss", "filter-loss-no-rule", "report-mismatch"}
BOUNDARY_RATIOS = {"near-threshold-drop": 0.81, "below-alert-band": 0.83}


@dataclass(frozen=True)
class TrafficDay:
    day: date
    case: str
    web_only: tuple[int, ...]
    mobile_only: tuple[int, ...]
    both: tuple[int, ...]

    @property
    def raw_dau(self) -> int:
        return len(self.web_only) + len(self.mobile_only) + len(self.both)

    @property
    def web_dau(self) -> int:
        return len(self.web_only) + len(self.both)


@dataclass(frozen=True)
class EvaluationDay:
    day: str
    phase: str
    case: str
    raw_dau: int
    report_dau: int | None
    baseline_dau: float | None
    finding: str | None
    source_users: dict[str, int]
    evidence: dict
    publications: list[dict]


def _baseline(history: list[int | None]) -> float | None:
    counts = history[-BASELINE_DAYS:]
    if len(counts) != BASELINE_DAYS or None in counts:
        return None
    return sum(count for count in counts if count is not None) / BASELINE_DAYS


def timeline_days(start_day: date = START_DAY, seed: int = SEED) -> list[TrafficDay]:
    rng = Random(seed)
    days = []
    report_counts = []
    previous: set[int] = set()
    for offset in range(DAYS):
        day = start_day + timedelta(days=offset)
        case = CASES_BY_OFFSET.get(offset, "healthy")
        low, high = (86, 92) if day.weekday() >= 5 else (97, 104)
        active_users = rng.randint(low, high)
        if case == "activity-drop":
            active_users = 62
        if case in BOUNDARY_RATIOS:
            baseline = _baseline(report_counts)
            if baseline is None:
                raise ValueError(f"{day}: the boundary sample needs seven published reports.")
            active_users = round(baseline * BOUNDARY_RATIOS[case])

        overlap_percent = rng.randint(75, 85)
        keep = min(len(previous), round(active_users * overlap_percent / 100))
        returning = rng.sample(sorted(previous), keep)
        incoming = rng.sample(sorted(USER_POOL - previous), active_users - keep)
        previous = set(returning + incoming)

        sample = TrafficDay(
            day=day, case=case,
            web_only=tuple(user for user in sorted(previous) if user % 20 < 11),
            mobile_only=tuple(user for user in sorted(previous) if 11 <= user % 20 < 17),
            both=tuple(user for user in sorted(previous) if user % 20 >= 17),
        )
        days.append(sample)
        report_counts.append(_expected_report_dau(sample))
    return days


def _timeline_events(sample: TrafficDay, rng: Random) -> list[RawEvent]:
    midnight = datetime.combine(sample.day, datetime.min.time(), UTC)
    records: list[RawEvent] = []
    # Keep both device preferences and day membership reproducible with separate random streams.
    for source, users in (("web", sample.web_only + sample.both), ("mobile", sample.mobile_only + sample.both)):
        late = sample.case == "late-arrival" and source == "mobile"
        for user in users:
            for _ in range(rng.randint(1, 3)):
                seconds = rng.randint(24 * 3600 + 60, 27 * 3600) if late else rng.randint(60, 24 * 3600 - 1)
                records.append((sample.day, str(user), source, rng.choice(ACTIVE_KINDS), midnight + timedelta(seconds=seconds)))
    records.append((sample.day, "background-only", "web", "background_sync", midnight + timedelta(hours=15)))
    return records


def _expected_report_dau(sample: TrafficDay) -> int | None:
    if sample.case == "missing-report":
        return None
    if sample.case in LOSS_CASES:
        return sample.web_dau
    return sample.raw_dau


def _expected_evidence(sample: TrafficDay) -> dict:
    missing = len(sample.mobile_only)
    by_source = [{"source": "mobile", "missing_users": missing}]
    if sample.case == "late-arrival":
        return {"late_arrival_users": {"missing_users": missing, "missing_by_source": by_source}}
    if sample.case in ("filter-loss", "filter-loss-no-rule"):
        evidence = {"cleaning_user_diff": {"missing_users": missing, "missing_by_source": by_source}}
        if sample.case == "filter-loss":
            evidence["replay_cleaning_rule"] = {"matches_clean_users": True}
        return evidence
    if sample.case == "report-mismatch":
        return {"report_reconciliation": {"status": "mismatch", "report_minus_clean": -missing}}
    if sample.case == "near-threshold-drop":
        return {"report_reconciliation": {"trigger_reasons": ["historical_drop_near_threshold"]}}
    if sample.case == "below-alert-band":
        return {"report_reconciliation": {"trigger_reasons": []}}
    return {}


def _publication_expectations(sample: TrafficDay, ids: tuple[int, ...], dau: int | None) -> list[dict]:
    cutoff = datetime.combine(sample.day + timedelta(days=1), datetime.min.time(), UTC)
    counts = (sample.web_dau, dau) if sample.case == "republished" else (dau,)
    return [
        {
            "publish_run_id": batch_id,
            "report_dau": counts[index],
            "finished_at": (cutoff + timedelta(minutes=2 + index * 2)).isoformat(),
        }
        for index, batch_id in enumerate(ids)
    ]


def populate_timeline(db: Connection, *, start_day: date = START_DAY, seed: int = SEED) -> dict:
    days = timeline_days(start_day, seed)
    event_rng = Random(seed)
    publications = populate_days(
        db, [SampleDay(sample.day, sample.case) for sample in days],
        daily_events={sample.day: _timeline_events(sample, event_rng) for sample in days},
    )
    rows = []
    report_counts = [_expected_report_dau(sample) for sample in days]
    for index, sample in enumerate(days):
        phase = "baseline" if index < BASELINE_DAYS else "evaluation"
        report_dau = report_counts[index]
        baseline = _baseline(report_counts[max(0, index - BASELINE_DAYS):index]) if report_dau is not None else None
        default_finding = "no_anomaly" if baseline is not None else "insufficient_history"
        rows.append(asdict(EvaluationDay(
            day=sample.day.isoformat(), phase=phase, case=sample.case,
            raw_dau=sample.raw_dau, report_dau=report_dau,
            baseline_dau=baseline, finding=FINDINGS.get(sample.case, default_finding) if phase == "evaluation" else None,
            source_users={
                "web_only": len(sample.web_only), "mobile_only": len(sample.mobile_only), "both": len(sample.both),
            },
            evidence=_expected_evidence(sample), publications=_publication_expectations(
                sample, publications[sample.day], report_dau,
            ),
        )))
    return {
        "version": FORMAT_VERSION, "seed": seed, "start_day": days[0].day.isoformat(),
        "end_day": days[-1].day.isoformat(), "baseline_days": BASELINE_DAYS, "days": rows,
    }
