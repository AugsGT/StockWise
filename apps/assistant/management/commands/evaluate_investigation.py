"""Scores investigation intake, then runs each recognised investigation to the end.

Compares word patterns alone (what the assistant did before) with patterns plus the local
model. Needs an empty, disposable database; everything written is rolled back.
"""

import json
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.analytics import benchmark_data
from apps.assistant import chat, investigate, investigation, ollama, planner
from apps.assistant.evaluation import report as reporting
from apps.assistant.runner import run_tool
from apps.catalog.models import Product
from apps.core import clock

CASES = Path(__file__).parents[2] / "evaluation" / "investigation_heldout_v1.json"


def score(case, user, use_model):
    trace = {}
    started = time.monotonic()
    intake = planner.understand(case["question"], use_model, trace=trace)
    seconds = round(time.monotonic() - started, 2)
    result = {
        "id": case["id"], "question": case["question"], "intake": intake, "seconds": seconds,
        "trace": trace, "status": None, "checks_ok": None,
    }
    if case["intent"] == "other":
        result["passed"] = intake is None
        return result
    if intake is None:
        result["passed"] = False
        return result
    products = investigate.matching_products(intake["name"])
    found = products[0].name if len(products) == 1 else None
    result["passed"] = found == case["product"]
    if case.get("checks"):
        result["checks_ok"] = set(case["checks"]) <= set(intake["checks"])
    if found:
        def call(name, arguments):
            return run_tool(user, name, arguments, "assistant")

        report = investigation.run(case["question"], products[0], intake, call)
        result.update(status=report["status"], tools=[step["tool"] for step in report["steps"]])
    return result


def totals(cases, results):
    shortage = [r for c, r in zip(cases, results) if c["intent"] == "shortage"]
    other = [r for c, r in zip(cases, results) if c["intent"] == "other"]
    checked = [r["checks_ok"] for r in results if r["checks_ok"] is not None]
    ran = [r["status"] for r in results if r["status"]]
    return {
        "passed": f"{sum(r['passed'] for r in results)} of {len(results)}",
        "shortage_recognised_and_resolved": f"{sum(r['passed'] for r in shortage)} of {len(shortage)}",
        "other_questions_left_alone": f"{sum(r['passed'] for r in other)} of {len(other)}",
        "asked_checks_selected": f"{sum(checked)} of {len(checked)}",
        "investigations_complete": f"{ran.count('COMPLETE')} of {len(ran)}",
    }


class Command(BaseCommand):
    help = "Score the shortage investigation's intake. Use --settings=config.settings_owner."

    def add_arguments(self, parser):
        parser.add_argument("--questions", type=Path, default=CASES)
        parser.add_argument("--repeat", type=int, default=1, help="Runs with the model.")
        parser.add_argument("--output", type=Path, help="Write every case to this JSON file.")

    def handle(self, *args, **options):
        if Product.objects.exists():
            raise CommandError("This needs an empty, disposable database.")
        use_model = chat.provider() == "ollama"
        if use_model:
            ready, text = ollama.status()
            if not ready:
                raise CommandError(text)
        data = json.loads(options["questions"].read_text(encoding="utf-8"))
        cases = data["cases"]
        output = {
            "version": data["version"], "provenance": reporting.provenance(options["questions"]),
            "model": settings.ASSISTANT_MODEL if use_model else None, "runs": {},
        }
        with transaction.atomic(), clock.freeze(benchmark_data.moment()):
            user = benchmark_data.build()
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")
            modes = [("patterns_only", False, 1)]
            if use_model:
                modes.append(("patterns_and_model", True, options["repeat"]))
            for name, with_model, repeat in modes:
                for number in range(1, repeat + 1):
                    results = [score(case, user, with_model) for case in cases]
                    label = f"{name}_{number}"
                    output["runs"][label] = {"totals": totals(cases, results), "results": results}
                    self.stdout.write(f"\n{label}: {json.dumps(totals(cases, results))}")
                    for item in results:
                        if not item["passed"] or item["checks_ok"] is False:
                            self.stdout.write(f"  FAIL {item['id']} {item['question']} -> {item['intake']}")
                    slow = max(item["seconds"] for item in results)
                    self.stdout.write(f"  longest intake {slow}s")
            transaction.set_rollback(True)
        if options["output"]:
            options["output"].write_text(json.dumps(output, indent=1, default=str), encoding="utf-8")
