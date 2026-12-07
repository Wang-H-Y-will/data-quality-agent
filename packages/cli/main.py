"""Run a DAU diagnosis by date through the internal evidence service."""

import argparse
import json
from datetime import date

from packages.agent.evidence_client import EvidenceClient, EvidenceUnavailable
from packages.agent.workflow import diagnose
from packages.ai.llm import DeepSeekError, explain
from packages.data.fixtures import DAY


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose a DAU report through the evidence service.")
    parser.add_argument("--day", type=date.fromisoformat, default=DAY)
    parser.add_argument("--llm", action="store_true", help="Explain the diagnosis using DeepSeek.")
    arguments = parser.parse_args()
    try:
        with EvidenceClient.connection() as evidence:
            report = diagnose(evidence, arguments.day.isoformat())
    except EvidenceUnavailable as exc:
        parser.exit(1, f"{exc}\n")

    exit_code = 0
    if arguments.llm:
        try:
            report["llm"] = explain(report)
        except DeepSeekError as exc:
            report["llm"] = exc.details()
            exit_code = 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return exit_code

