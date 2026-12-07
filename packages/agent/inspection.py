"""Resolve and diagnose a single publication without duplicating reports."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.agent.evidence_client import EvidenceChanged, EvidenceClient
from packages.agent.service import read_saved_diagnosis, run_saved_diagnosis
from packages.agent.workflow import diagnose
from packages.data.inspections import find_active_inspection, reserve_inspection
from packages.data.postgres import connect_reports
from packages.evidence_service.contracts import PrecheckRequest, PrecheckResponse

LEASE_SECONDS = 90
Publication = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)] | Literal["missing", "unlinked"]


class InspectionTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    publication: Publication

    def key(self) -> str:
        publication = f"publish:{self.publication}" if isinstance(self.publication, int) else self.publication
        return f"{self.day.isoformat()}:{publication}"


def _target_for(initial: PrecheckResponse) -> InspectionTarget:
    publication: Publication = initial.publish_run_id or (
        "missing" if len(initial.evidence) == 1 else "unlinked"
    )
    return InspectionTarget(day=initial.day, publication=publication)


def resolve_inspection_target(day: date) -> InspectionTarget:
    with EvidenceClient.connection() as source:
        return _target_for(source.precheck(PrecheckRequest(day=day)))


def _active_report(key: str) -> dict | None:
    with connect_reports() as db:
        run_id = find_active_inspection(db, key)
    return read_saved_diagnosis(run_id) if run_id is not None else None


def run_inspection(target: InspectionTarget) -> dict:
    key = target.key()
    existing = _active_report(key)
    if existing is not None:
        return existing

    with EvidenceClient.connection() as source:
        initial = source.precheck(PrecheckRequest(day=target.day))
        if _target_for(initial) != target:
            existing = _active_report(key)
            if existing is not None:
                return existing
            raise EvidenceChanged("evidence_changed", stage="precheck")

        with connect_reports() as db:
            run_id, token = reserve_inspection(db, target.day, key, lease_seconds=LEASE_SECONDS)
        if token is None:
            return read_saved_diagnosis(run_id)

        return run_saved_diagnosis(
            run_id, lambda: diagnose(source, target.day.isoformat(), initial=initial),
            claim_token=token,
        )
