"""Measure DQ-01 rule-diagnosis HTTP latency in an isolated local database."""

import argparse
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from math import ceil
from statistics import median
from tempfile import TemporaryFile
from time import monotonic, perf_counter, sleep
from uuid import uuid4

import httpx
from psycopg import sql

from packages.data.fixtures import DAY, populate_sample
from packages.data.postgres import connect_local, create_schema


def _request(client, method, path, expected_status, **kwargs):
    started = perf_counter()
    response = client.request(method, path, **kwargs)
    elapsed_ms = (perf_counter() - started) * 1000
    if response.status_code != expected_status:
        raise RuntimeError(f"{method} {path} returned HTTP {response.status_code}.")
    return elapsed_ms, response.json()


def _cycle(client):
    post_ms, created = _request(client, "POST", "/diagnoses", 201, json={"day": DAY.isoformat()})
    if (created["finding"], created["baseline_dau"], created["report_dau"]) != (
        "cleaning_rule_misfilter", 100, 60,
    ):
        raise RuntimeError("The benchmark did not produce the expected DQ-01 diagnosis.")
    run_id = created["run_id"]
    history_ms, history = _request(client, "GET", "/diagnoses", 200, params={"limit": 20})
    if not history or history[0]["run_id"] != run_id:
        raise RuntimeError("The new diagnosis was not found at the top of the history list.")
    detail_ms, detail = _request(client, "GET", f"/diagnoses/{run_id}", 200)
    if detail != created:
        raise RuntimeError("The saved diagnosis differs from the original response.")
    return {"start_diagnosis": post_ms, "load_history": history_ms, "read_report": detail_ms}


def _wait_until_ready(client, server, output, readiness_path, readiness_status):
    deadline = monotonic() + 15
    while monotonic() < deadline and server.poll() is None:
        try:
            if client.get(readiness_path).status_code == readiness_status:
                return
        except httpx.TransportError:
            pass
        sleep(0.1)
    output.seek(0)
    raise RuntimeError(f"The local benchmark API did not become ready. {output.read()[-1000:]}")


@contextmanager
def _serve(app, env, readiness_path, readiness_status):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with TemporaryFile(mode="w+t", encoding="utf-8") as output:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", app,
             "--host", "127.0.0.1", "--port", str(port), "--workers", "1", "--log-level", "warning"],
            env={**os.environ, **env},
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                _wait_until_ready(client, server, output, readiness_path, readiness_status)
                yield client
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def _measure_http(conninfo, warmup, samples):
    token = uuid4().hex
    with _serve(
        "packages.evidence_service.app:app",
        {"DQ_BUSINESS_DATABASE_URL": conninfo, "DQ_EVIDENCE_TOKEN": token},
        "/internal/evidence/precheck", 405,
    ) as evidence, _serve(
        "packages.api.app:app",
        {
            "DQ_REPORT_DATABASE_URL": conninfo, "DQ_DISABLE_LLM": "1",
            "DQ_EVIDENCE_URL": str(evidence.base_url), "DQ_EVIDENCE_TOKEN": token,
        },
        "/openapi.json", 200,
    ) as client:
        for _ in range(warmup):
            _cycle(client)
        return [_cycle(client) for _ in range(samples)]


def benchmark(warmup, samples):
    database = f"dq_latency_test_{uuid4().hex}"
    identifier = sql.Identifier(database)
    with connect_local("postgres", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            with connect_local(database) as db:
                create_schema(db)
                populate_sample(db, "filter-loss")
                conninfo = db.info.dsn
            cycles = _measure_http(conninfo, warmup, samples)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))

    results = {}
    for request in cycles[0]:
        timings = sorted(cycle[request] for cycle in cycles)
        results[request] = {
            "min": round(timings[0], 2),
            "p50": round(median(timings), 2),
            "p95": round(timings[ceil(0.95 * samples) - 1], 2),
            "max": round(timings[-1], 2),
        }
    return {
        "case": "filter-loss", "day": DAY.isoformat(),
        "warmup_cycles": warmup, "measured_cycles": samples, "request_latency_ms": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--samples", type=int, default=30)
    args = parser.parse_args()
    if args.warmup < 0 or args.samples < 1:
        parser.error("--warmup must be nonnegative and --samples must be positive.")
    print(json.dumps(benchmark(args.warmup, args.samples), indent=2))


if __name__ == "__main__":
    main()
