"""Records the start and outcome of each scheduled command."""

from contextlib import contextmanager

from django.utils import timezone

from apps.core import context
from apps.core.models import JobRun


@contextmanager
def job_run(name):
    run = JobRun.objects.create(name=name, started_at=timezone.now())
    result = {"message": ""}
    try:
        with context.use_channel("job"):
            yield result
    except Exception as error:
        run.outcome, run.message = "FAILED", f"{type(error).__name__}: {error}"[:2000]
        raise
    else:
        run.outcome, run.message = "OK", result["message"][:2000]
    finally:
        run.finished_at = timezone.now()
        run.save()
