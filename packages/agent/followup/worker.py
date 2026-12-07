"""Resume durable report questions from PostgreSQL."""

import logging
import os
from asyncio import to_thread
from contextlib import asynccontextmanager
from threading import Event, Thread

from psycopg import OperationalError

from packages.agent.followup.contracts import FollowupRequest
from packages.agent.followup.service import reply_to_report
from packages.data.diagnosis_runs import read_run
from packages.data.followup_turns import claim_turn, finish_turn, previous_context
from packages.data.postgres import connect_reports

LOGGER = logging.getLogger(__name__)
# Longer than the model request deadline, with room for reading and saving the report.
LEASE_SECONDS = 30
MAX_ATTEMPTS = 2


def process_next_turn() -> bool:
    with connect_reports() as db:
        turn = claim_turn(db, lease_seconds=LEASE_SECONDS, max_attempts=MAX_ATTEMPTS)
    if turn is None:
        return False

    result = None
    try:
        with connect_reports() as db:
            report = read_run(db, turn["run_id"])
            context = previous_context(db, turn["run_id"], turn["id"])
        if report is None:
            raise LookupError("Diagnostic report disappeared.")
        result = reply_to_report(
            turn["run_id"], report, FollowupRequest(question=turn["question"], context=context),
        )
    except OperationalError:
        # Leave this claim recoverable when PostgreSQL is available again.
        raise
    except Exception as exc:
        LOGGER.error("Follow-up turn %s failed (%s)", turn["id"], type(exc).__name__)

    with connect_reports() as db:
        finish_turn(db, turn, result)
    return True


def _work(stop: Event) -> None:
    while not stop.is_set():
        try:
            if not process_next_turn():
                stop.wait(1)
        except Exception as exc:
            LOGGER.warning("Follow-up worker waiting to retry (%s)", type(exc).__name__)
            stop.wait(3)


@asynccontextmanager
async def followup_lifespan(_app):
    if not os.getenv("DQ_REPORT_DATABASE_URL"):
        yield
        return

    stop = Event()
    worker = Thread(target=_work, args=(stop,), name="report-followups", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        await to_thread(worker.join, 2)
