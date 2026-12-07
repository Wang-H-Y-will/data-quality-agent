"""Authenticated HTTP entry points for the internal evidence service."""

import hmac
import logging
import os
from contextlib import contextmanager

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from packages.evidence_service.contracts import DetailsRequest, DetailsResponse, PrecheckRequest, PrecheckResponse
from packages.evidence_service.service import EvidenceChanged, collect_details, collect_precheck

logger = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)
app = FastAPI(title="Internal DAU evidence", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _error) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "invalid_evidence_request"})


def require_agent(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    token = os.getenv("DQ_EVIDENCE_TOKEN", "").strip()
    if not token:
        raise HTTPException(503, detail="evidence_service_unconfigured")
    if credentials is None or not hmac.compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(401, detail="evidence_auth_required", headers={"WWW-Authenticate": "Bearer"})


@contextmanager
def evidence_transaction():
    dsn = os.getenv("DQ_BUSINESS_DATABASE_URL")
    if not dsn:
        raise HTTPException(503, detail="evidence_database_unconfigured")
    try:
        with psycopg.connect(dsn, connect_timeout=5, options="-c timezone=UTC") as db:
            with db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                db.execute("SET LOCAL statement_timeout = '8s'")
                yield db
    except psycopg.Error as exc:
        logger.warning("Evidence database error sqlstate=%s", exc.sqlstate)
        configuration_error = isinstance(exc, psycopg.ProgrammingError) or exc.sqlstate in {
            "28000", "28P01", "3D000", "42501", "42P01", "42703",
        }
        code = "evidence_database_configuration_error" if configuration_error else "evidence_database_unavailable"
        raise HTTPException(503, detail=code) from None


@app.post("/internal/evidence/precheck", response_model=PrecheckResponse, dependencies=[Depends(require_agent)])
def precheck(request: PrecheckRequest) -> PrecheckResponse:
    with evidence_transaction() as db:
        return collect_precheck(db, request.day)


@app.post("/internal/evidence/details", response_model=DetailsResponse, dependencies=[Depends(require_agent)])
def details(request: DetailsRequest) -> DetailsResponse:
    try:
        with evidence_transaction() as db:
            return collect_details(db, request)
    except EvidenceChanged:
        raise HTTPException(409, detail="evidence_changed") from None

