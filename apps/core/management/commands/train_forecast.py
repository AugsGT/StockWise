"""Backtests the forecasting method and saves the model run and its report."""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core.jobs import job_run
from apps.forecasting import backtest, forecasters, public, report, services
from apps.forecasting.models import ModelRun


class Command(BaseCommand):
    help = "Train and evaluate the demand model. Schedule weekly for store data."

    def add_arguments(self, parser):
        parser.add_argument("--source", choices=["store", "public"], default="store")
        parser.add_argument("--data", nargs="+", help="Parquet file(s) for --source public.")
        parser.add_argument("--series", type=int, default=500, help="Public series to sample.")
        parser.add_argument("--report-dir", default=str(settings.BASE_DIR / "reports" / "forecasting"))

    def handle(self, *args, **options):
        if options["source"] == "public" and not options["data"]:
            raise CommandError("Give the dataset file(s) with --data. Nothing is downloaded for you.")
        with job_run("train_forecast") as job:
            try:
                run = self._public(options) if options["source"] == "public" else services.train_store()
            except backtest.NotEnoughData as problem:
                job["message"] = f"Not trained: {problem}"
            else:
                folder = Path(options["report_dir"])
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{run.version}.md"
                path.write_text(report.markdown(run.metrics, run.data_source), encoding="utf-8")
                gate = "passed" if run.metrics["gate"]["passed"] else "not passed"
                job["message"] = f"Run {run.version}: gate {gate}, status {run.status}. Report: {path}"
        self.stdout.write(job["message"])

    def _public(self, options):
        missing = [path for path in options["data"] if not Path(path).is_file()]
        if missing:
            raise CommandError(f"File not found: {missing[0]}")
        series = public.load(options["data"], options["series"])
        result = backtest.run(series, "P", public.scenarios)
        result["censoring"] = backtest.censoring_check(series)
        result["data"]["source"] = ModelRun.PUBLIC
        result["data"]["files"] = ", ".join(Path(path).name for path in options["data"])
        booster = forecasters.train(
            forecasters.Features(series), series.days - 1, result["chosen_objective"]
        )
        return services.save_run(series, result, booster, ModelRun.PUBLIC)
