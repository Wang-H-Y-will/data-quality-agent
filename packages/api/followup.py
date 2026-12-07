"""HTTP endpoints for saved report follow-ups."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, status
from psycopg import OperationalError, errors

from packages.agent.followup.contracts import FollowupTurn, QuestionSubmission
from packages.agent.followup.scope import IntentStatus, assess
from packages.agent.followup.service import OUT_OF_SCOPE
from packages.data.followup_turns import list_turns, retry_turn, submit_turn
from packages.data.postgres import connect_reports

router = APIRouter(prefix="/diagnoses/{run_id}/questions", tags=["report questions"])
RecordID = Annotated[int, Path(gt=0, le=2**63 - 1)]
DATABASE_ERRORS = (OperationalError, errors.UndefinedTable)
UNAVAILABLE = "暂时无法保存或读取追问，请稍后重试。"


def _report_day(db, run_id: int):
    report = db.execute("SELECT day, status FROM diagnosis_runs WHERE id = %s", (run_id,)).fetchone()
    if report is None:
        raise HTTPException(status_code=404, detail="诊断记录不存在。")
    if report[1] != "completed":
        raise HTTPException(status_code=409, detail="请等待诊断完成，或选择一份已经完成的报告。")
    return report[0]


@router.get("", response_model=list[FollowupTurn])
def read_questions(run_id: RecordID):
    try:
        with connect_reports() as db:
            _report_day(db, run_id)
            return list_turns(db, run_id)
    except DATABASE_ERRORS as exc:
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from exc


@router.post("", response_model=FollowupTurn, status_code=status.HTTP_202_ACCEPTED)
def ask_diagnosis(run_id: RecordID, request: QuestionSubmission):
    try:
        with connect_reports() as db:
            day = _report_day(db, run_id)
            blocked = assess(request.question, day, None).intent_status == IntentStatus.OUT_OF_SCOPE
            return submit_turn(
                db, run_id, request.request_id, "（问题已被范围检查拦截）" if blocked else request.question,
                refusal=OUT_OF_SCOPE if blocked else None,
            )
    except DATABASE_ERRORS as exc:
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from exc


@router.post("/{turn_id}/retry", response_model=FollowupTurn, status_code=status.HTTP_202_ACCEPTED)
def retry_question(run_id: RecordID, turn_id: RecordID):
    try:
        with connect_reports() as db:
            _report_day(db, run_id)
            turn = retry_turn(db, run_id, turn_id)
            if turn is None:
                raise HTTPException(status_code=404, detail="追问记录不存在。")
            if turn["status"] == "failed":
                raise HTTPException(status_code=409, detail="已有后续追问，请重新发送这个问题。")
            return turn
    except DATABASE_ERRORS as exc:
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from exc
