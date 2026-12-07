"""Resolve report-bound follow-up answers and carry only verified topic context."""

import logging
from datetime import date
from typing import Any

from packages.agent.followup.answers import answer_question
from packages.agent.followup.contracts import (
    TOPIC_LABELS, FollowupContext, FollowupRequest, FollowupResponse, Topic,
)
from packages.agent.followup.scope import IntentStatus, assess
from packages.ai.llm import DeepSeekError
from packages.ai.question_intent import choose_topic

logger = logging.getLogger(__name__)

OUT_OF_SCOPE = "我可以解释当前日活报告的人数、缺失来源、批次和诊断证据。这个问题超出了当前报告的答复范围。"
CLARIFY = "你想核对当前报告的哪一项？可以具体问人数、缺失来源、当次规则或对账结果。"


def reply_to_report(run_id: int, report: dict[str, Any], request: FollowupRequest) -> FollowupResponse:
    context = request.context
    if context and context.run_id != run_id:
        return FollowupResponse(
            run_id=run_id, status="clarify", answer="当前已切换到另一份报告，请明确要追问的内容。",
        )
    day = report["day"]
    report_day = date.fromisoformat(day) if isinstance(day, str) else day
    question = assess(request.question, report_day, context)
    intent_status = question.intent_status
    if intent_status == IntentStatus.OUT_OF_SCOPE:
        return FollowupResponse(run_id=run_id, status="out_of_scope", answer=OUT_OF_SCOPE, context=context)

    topic, stage, source = question.topic, question.stage, question.source
    if intent_status == IntentStatus.AMBIGUOUS:
        try:
            decision = choose_topic(question.text, question.hints, context=context, run_id=run_id)
        except DeepSeekError as exc:
            logger.info("Follow-up intent unavailable run_id=%s reason=%s", run_id, exc.code)
            options = "、".join(TOPIC_LABELS[item] for item in question.hints[:3])
            message = f"请明确想核对的内容，例如 {options}。" if options else CLARIFY
            return FollowupResponse(run_id=run_id, status="clarify", answer=message, context=context)
        if decision.status == "out_of_scope":
            return FollowupResponse(run_id=run_id, status="out_of_scope", answer=OUT_OF_SCOPE, context=context)
        if decision.status != "resolved" or not question.report_reference:
            return FollowupResponse(run_id=run_id, status="clarify", answer=CLARIFY, context=context)
        topic = decision.topic
        stage = decision.stage or stage
        source = source or decision.source
    if topic is None:
        return FollowupResponse(run_id=run_id, status="clarify", answer=CLARIFY, context=context)
    if topic in (Topic.CLEANING, Topic.MEMBERSHIP, Topic.RULE):
        stage = "cleaning"
    elif topic == Topic.ARRIVAL:
        stage = "arrival"
    elif topic == Topic.RECONCILIATION:
        stage = "publication"

    answer = answer_question(report, topic, stage, source)
    citations = {item["id"] for item in report["evidence"]}
    return FollowupResponse(
        run_id=run_id, status="insufficient_evidence" if answer.insufficient else "answered",
        answer=answer.text,
        evidence_ids=[identifier for identifier in answer.evidence if identifier in citations],
        context=FollowupContext(run_id=run_id, topic=topic, stage=stage, source=source),
    )

