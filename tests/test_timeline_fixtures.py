"""Verify the long-window fixtures and the diagnosis expectations they export."""

from datetime import UTC, date, datetime, timedelta
from unittest import TestCase

from packages.agent.workflow import diagnose
from packages.data.postgres import connect, create_schema
from packages.data.timeline_fixtures import BASELINE_DAYS, DAYS, START_DAY, populate_timeline, timeline_days
from packages.evals.timeline_cases import verify_report
from packages.evidence_service.service import LocalEvidence


class TimelineFixtureTests(TestCase):
    def test_calendar_is_reproducible_and_weekends_have_fewer_active_users(self):
        samples = timeline_days()
        self.assertEqual(samples, timeline_days())
        self.assertEqual(len(samples), DAYS)
        self.assertEqual([sample.day for sample in samples], [
            START_DAY + timedelta(days=offset) for offset in range(DAYS)
        ])
        self.assertTrue(all(sample.case == "healthy" for sample in samples[:BASELINE_DAYS]))
        for sample in samples:
            if sample.case == "healthy":
                bounds = (86, 92) if sample.day.weekday() >= 5 else (97, 104)
                self.assertTrue(bounds[0] <= sample.raw_dau <= bounds[1])

    def test_labeled_dates_match_real_batches_and_diagnoses(self):
        with connect() as db:
            create_schema(db, temporary=True)
            manifest = populate_timeline(db)
            source = LocalEvidence(db)

            self.assertEqual(manifest["days"][-1]["day"], "2026-12-06")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dau_daily").fetchone()[0], 41)
            raw = db.execute("""
                SELECT COUNT(*), COUNT(DISTINCT received_at::time) FROM raw_events
            """).fetchone()
            self.assertGreater(raw[0], 8000)
            self.assertGreater(raw[1], 100)
            dual_user_days = db.execute("""
                SELECT COUNT(*) FROM (
                    SELECT day, user_id FROM active_events
                    GROUP BY day, user_id HAVING COUNT(DISTINCT source) = 2
                ) AS dual
            """).fetchone()[0]
            self.assertEqual(dual_user_days, sum(row["source_users"]["both"] for row in manifest["days"]))
            self.assertGreater(dual_user_days, 300)

            source_users = {
                day.isoformat(): {"web_only": web, "mobile_only": mobile, "both": both}
                for day, web, mobile, both in db.execute("""
                    WITH daily_users AS (
                        SELECT day, user_id, BOOL_OR(source = 'web') AS web, BOOL_OR(source = 'mobile') AS mobile
                        FROM active_events GROUP BY day, user_id
                    )
                    SELECT day, COUNT(*) FILTER (WHERE web AND NOT mobile),
                        COUNT(*) FILTER (WHERE mobile AND NOT web), COUNT(*) FILTER (WHERE web AND mobile)
                    FROM daily_users GROUP BY day
                """)
            }

            checked = 0
            for day in manifest["days"]:
                self.assertEqual(source_users[day["day"]], day["source_users"])
                if day["phase"] == "evaluation":
                    with self.subTest(day=day["day"], case=day["case"]):
                        verify_report(day, {"day": day["day"], **_full_result(source, day)})
                    checked += 1
            self.assertEqual(checked, 35)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pipeline_runs WHERE stage = 'publish'").fetchone()[0], 42)

            republished = next(day for day in manifest["days"] if day["case"] == "republished")
            target = date.fromisoformat(republished["day"])
            batches = db.execute("""
                SELECT id, finished_at, upstream_run_id FROM pipeline_runs
                WHERE stage = 'publish' AND day = %s ORDER BY finished_at
            """, (target,)).fetchall()
            self.assertEqual(len(batches), 2)
            self.assertEqual(batches[0][2], batches[1][2])
            for batch, expected in zip(batches, republished["publications"], strict=True):
                self.assertEqual(batch[0], expected["publish_run_id"])
                self.assertEqual(batch[1], datetime.fromisoformat(expected["finished_at"]).astimezone(UTC))


def _full_result(source, expected):
    result = diagnose(source, expected["day"])
    return {**result, "report_dau": result.get("report_dau"), "baseline_dau": result.get("baseline_dau")}
