"""Trigger a deduplicated publication inspection from Airflow."""

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from airflow.sdk import CronTriggerTimetable, DAG, Param, get_current_context, task

logger = logging.getLogger(__name__)


def request_json(path: str, *, body: dict | None = None, timeout: float = 60) -> dict:
    url = os.environ["DQ_AGENT_API_BASE_URL"].rstrip("/") + path
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 409:
            raise RuntimeError("待查批次已经更新，请重新取得巡检目标。") from error
        raise RuntimeError(f"诊断接口返回 HTTP {error.code}，请核对 Agent 日志。") from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError("诊断请求未拿到响应，请检查 Agent 服务及报告历史。") from error


def wait_for_report(result: dict) -> dict:
    deadline = monotonic() + 25
    path = f"/diagnoses/{int(result['run_id'])}"
    while result["status"] == "running":
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(f"诊断 {result['run_id']} 仍在执行，请稍后按编号回查。")
        sleep(min(1, remaining))
        result = request_json(path, timeout=min(5, remaining))
    return result


with DAG(
    dag_id="dau_report_inspection",
    description="按日报发布批次调用去重巡检接口",
    start_date=datetime(2026, 12, 6, tzinfo=UTC),
    schedule=CronTriggerTimetable("5 0 * * *", timezone="UTC"),
    catchup=False,
    max_active_runs=1,
    params={"day": Param("2026-12-02", type="string", format="date", title="待查 UTC 日期")},
    tags=["data-quality", "demo"],
) as dag:

    @task(retries=0, execution_timeout=timedelta(seconds=30))
    def resolve_target() -> dict:
        context = get_current_context()
        if context["dag_run"].run_type == "scheduled":
            scheduled_at = context.get("data_interval_end")
            if scheduled_at is None:
                raise RuntimeError("定时巡检缺少计划触发时间。")
            day = (scheduled_at.astimezone(UTC).date() - timedelta(days=1)).isoformat()
        else:
            day = context["params"]["day"]
        query = urlencode({"day": day})
        return request_json("/internal/inspections/target?" + query, timeout=20)

    @task(retries=0, execution_timeout=timedelta(seconds=90))
    def start_diagnosis(target: dict) -> dict:
        result = wait_for_report(request_json("/internal/inspections", body=target))
        if result["status"] != "completed" or result["day"] != target["day"]:
            raise RuntimeError(f"诊断 {result['run_id']} 未返回待查日期的已完成报告。")
        logger.info(
            "诊断完成 day=%s publication=%s run_id=%s finding=%s report_dau=%s",
            target["day"], target["publication"], result["run_id"],
            result["finding"], result["report_dau"],
        )
        return {field: result[field] for field in ("run_id", "finding", "report_dau")}

    start_diagnosis(resolve_target())
