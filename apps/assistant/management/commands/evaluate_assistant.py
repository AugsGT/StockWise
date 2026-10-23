"""Runs an assistant question set against the configured provider and prints the score."""

import json
from collections import Counter
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.accounts.models import User
from apps.accounts.roles import require
from apps.analytics import benchmark_data
from apps.assistant import chat, ollama
from apps.assistant.evaluation import analytics, report, runner
from apps.assistant.models import ToolCall
from apps.catalog.models import Product
from apps.core import clock


def _percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else None


class Command(BaseCommand):
    help = (
        "Score the assistant on a versioned question set. With ASSISTANT_PROVIDER=anthropic "
        "this makes paid API calls and sends store data to Anthropic."
    )

    def add_arguments(self, parser):
        parser.add_argument("--user", help="Username of a manager or administrator.")
        parser.add_argument(
            "--analytics", action="store_true",
            help="Use the analytics question set on its own invented data. Needs an empty database; "
                 "everything written is rolled back.",
        )
        parser.add_argument(
            "--conversation", action="store_true",
            help="Use the multi-step, follow-up and failure set. Same needs as --analytics.",
        )
        parser.add_argument(
            "--questions", help="Another question file in the analytics format. Same needs as --analytics.",
        )
        parser.add_argument("--paid", action="store_true", help="Allow paid language-model calls.")
        parser.add_argument("--repeat", type=int, default=1, help="Run the whole set this many times.")
        parser.add_argument("--output", help="Write every answer and timing to this JSON file.")

    def handle(self, *args, **options):
        own_data = options["analytics"] or options["conversation"] or bool(options["questions"])
        user = None
        if not own_data:
            user = User.objects.filter(username=options["user"]).first()
            if user is None:
                raise CommandError("There is no such user.")
            require(user, "assistant.use")
        mode = chat.provider()
        if mode == "off":
            raise CommandError("The assistant is switched off.")
        if mode == "anthropic" and not options["paid"]:
            raise CommandError("This would make paid API calls. Add --paid to allow them.")
        if mode == "ollama":
            ready, text = ollama.status()
            if not ready:
                raise CommandError(text)
        self.stdout.write(f"Provider: {chat.PROVIDERS[mode]}")
        path = analytics.CONVERSATION if options["conversation"] else analytics.QUESTIONS
        if options["questions"]:
            path = Path(options["questions"])
            if not path.is_file():
                raise CommandError("There is no such question file.")
        origin = report.provenance(path if own_data else runner.QUESTIONS)
        if own_data:
            version = analytics.load(path)["version"]
        else:
            version = runner.load()["version"]
            self.stdout.write("The draft-order case leaves proposals that expire unconfirmed.")

        model_calls = self._record_model_calls()
        runs = []
        for number in range(1, options["repeat"] + 1):
            results, tool_ms = self.own_data_results(path) if own_data else (runner.run(user), [])
            self._print(number, version, results)
            runs.append({"results": results, "tool_ms": tool_ms})
            if options["output"]:
                # Written after every run, so a long evaluation cannot lose everything.
                Path(options["output"]).write_text(json.dumps(
                    {"provider": mode, "version": version, "provenance": origin, "runs": runs,
                     "summary": {key: report.summary(runs, key) for key in ("passed", "strict_passed")},
                     "model_calls": model_calls},
                    indent=1, default=str,
                ), encoding="utf-8")
        self._summary(runs, model_calls)

    def _record_model_calls(self):
        """Keeps the timings Ollama reports for each call."""
        calls = []
        original = ollama._chat
        fields = ("prompt_eval_count", "eval_count", "eval_duration", "load_duration", "total_duration")

        def recorded(messages, tools, timeout):
            reply = original(messages, tools, timeout)
            calls.append({name: reply.get(name) for name in fields})
            return reply

        ollama._chat = recorded
        return calls

    def _print(self, number, version, results):
        for item in results:
            state = {True: "pass", False: "FAIL", None: "skip"}[item["passed"]]
            took = f" {item['seconds']:5.1f}s" if "seconds" in item else ""
            self.stdout.write(f"{state}  {item['id']:4}{took} {item['question']}  {item['reason']}")
        scored = [item for item in results if item["passed"] is not None]
        passed = sum(item["passed"] for item in scored)
        self.stdout.write(
            f"Run {number}, question set version {version}: {passed} of {len(scored)} passed, "
            f"{len(results) - len(scored)} skipped."
        )
        self.stdout.flush()

    def _summary(self, runs, model_calls):
        results = [item for run in runs for item in run["results"] if item["passed"] is not None]
        for key, label in [("passed", "Score"), ("strict_passed", "Strict score")]:
            figures = report.summary(runs, key)
            if figures:
                low, high = figures["interval_95"]
                self.stdout.write(
                    f"{label}: {figures['pass_percent']}% of {figures['cases']} cases "
                    f"(95% interval {low} to {high}); same outcome in every run: "
                    f"{figures['same_outcome_every_run']}"
                )
        total, passed = Counter(), Counter()
        for item in results:
            total[item["category"]] += 1
            passed[item["category"]] += item["passed"]
        for category in sorted(total):
            self.stdout.write(f"  {category:14} {passed[category]}/{total[category]}")
        seconds = [item["seconds"] for item in results]
        if seconds:
            self.stdout.write(
                f"Seconds per question: average {sum(seconds) / len(seconds):.1f}, "
                f"95th percentile {_percentile(seconds, 0.95):.1f}, longest {max(seconds):.1f}"
            )
        generating = sum(c["eval_duration"] or 0 for c in model_calls)
        if generating:
            tokens = sum(c["eval_count"] or 0 for c in model_calls)
            self.stdout.write(
                f"Model calls: {len(model_calls)}, {tokens / (generating / 1e9):.0f} tokens/s, "
                f"largest prompt {max(c['prompt_eval_count'] or 0 for c in model_calls)} tokens, "
                f"longest load {max(c['load_duration'] or 0 for c in model_calls) / 1e9:.1f}s"
            )
        tool_ms = [ms for run in runs for ms in run["tool_ms"]]
        if tool_ms:
            self.stdout.write(
                f"Tool time (ms): average {sum(tool_ms) / len(tool_ms):.0f}, "
                f"95th percentile {_percentile(tool_ms, 0.95)}"
            )

    def own_data_results(self, path):
        if Product.objects.exists():
            raise CommandError("This question set needs an empty, disposable database.")
        with transaction.atomic(), clock.freeze(benchmark_data.moment()):
            user = benchmark_data.build()
            # Uncommitted rows have no planner statistics, and some queries then time out.
            # Only the owner role can analyse; use --settings=config.settings_owner.
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")
            results = analytics.run(user, path)
            tool_ms = list(ToolCall.objects.values_list("duration_ms", flat=True))
            transaction.set_rollback(True)
        return results, tool_ms
