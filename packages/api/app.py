"""FastAPI entry point for starting and retrieving diagnostics."""

import mimetypes
from datetime import date
from pathlib import Path as FilePath
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Path, Query, status
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError

from packages.agent.evidence_client import EvidenceUnavailable
from packages.agent.followup.worker import followup_lifespan
from packages.agent.inspection import InspectionTarget, resolve_inspection_target, run_inspection
from packages.agent.service import DiagnosisFailed, get_diagnosis, list_diagnoses, run_diagnosis
from packages.api.followup import router as followup_router
from packages.api.schemas import DiagnosisListItem, DiagnosisRequest, DiagnosisResponse

FRONTEND_DIR = FilePath(__file__).resolve().parents[2] / "frontend"
mimetypes.add_type("image/webp", ".webp")
app = FastAPI(title="SaaS 日活日报异常诊断", lifespan=followup_lifespan)
app.include_router(followup_router)
app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")


@app.get("/", include_in_schema=False)
def landing(run_id: str | None = None) -> Response:
    if run_id is not None:
        return RedirectResponse("/workspace?" + urlencode({"run_id": run_id}))
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/workspace", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "workspace.html")


def _diagnosis_http_error(exc: DiagnosisFailed | EvidenceUnavailable) -> HTTPException:
    run_id = exc.run_id if isinstance(exc, DiagnosisFailed) else None
    evidence_error = exc.evidence_error if isinstance(exc, DiagnosisFailed) else exc
    detail = {"code": "diagnosis_failed", "message": str(exc)}
    if run_id is not None:
        detail["run_id"] = run_id
    status_code = 500
    if evidence_error:
        status_code = {
            "evidence_timeout": 504, "evidence_invalid_response": 502, "evidence_changed": 409,
        }.get(evidence_error.code, 503)
        detail.update(
            code=evidence_error.code, stage=evidence_error.stage,
            attempts=evidence_error.attempts, upstream_status=evidence_error.http_status,
        )
    return HTTPException(status_code=status_code, detail=detail)


@app.post("/diagnoses", response_model=DiagnosisResponse, status_code=status.HTTP_201_CREATED)
def start_diagnosis(request: DiagnosisRequest):
    try:
        return run_diagnosis(request.day)
    except DiagnosisFailed as exc:
        raise _diagnosis_http_error(exc) from exc
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="暂时无法连接 PostgreSQL。") from exc


@app.get("/internal/inspections/target", response_model=InspectionTarget)
def inspection_target(day: date):
    try:
        return resolve_inspection_target(day)
    except EvidenceUnavailable as exc:
        raise _diagnosis_http_error(exc) from exc


@app.post("/internal/inspections", response_model=DiagnosisResponse)
def inspect_publication(target: InspectionTarget, response: Response):
    try:
        report = run_inspection(target)
    except (DiagnosisFailed, EvidenceUnavailable) as exc:
        raise _diagnosis_http_error(exc) from exc
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="暂时无法连接 PostgreSQL。") from exc
    if report["status"] == "running":
        response.status_code = status.HTTP_202_ACCEPTED
    return report


@app.get("/diagnoses", response_model=list[DiagnosisListItem])
def diagnosis_history(day: date | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    try:
        return list_diagnoses(day, limit)
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="暂时无法连接 PostgreSQL。") from exc


@app.get("/diagnoses/{run_id}", response_model=DiagnosisResponse)
def read_diagnosis(run_id: Annotated[int, Path(gt=0, le=2**63 - 1)]):
    try:
        diagnosis = get_diagnosis(run_id)
    except OperationalError as exc:
        raise HTTPException(status_code=503, detail="暂时无法连接 PostgreSQL。") from exc
    if diagnosis is None:
        raise HTTPException(status_code=404, detail="诊断记录不存在。")
    return diagnosis
