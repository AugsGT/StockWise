"""Where a saved result came from, and how much a score can be trusted."""

import hashlib
import math
import subprocess
from collections import defaultdict

from django.conf import settings
from django.utils import timezone

from apps.assistant import chat, ollama

# The code that decides how an answer is produced and scored.
SOURCES = ["apps/assistant", "apps/analytics"]


def _git(*arguments):
    try:
        done = subprocess.run(
            ["git", *arguments], cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=10, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def _source_hash():
    """Of the files themselves, so that uncommitted work can still be told apart."""
    digest = hashlib.sha256()
    for folder in SOURCES:
        for path in sorted((settings.BASE_DIR / folder).rglob("*")):
            if path.suffix in (".py", ".json"):
                digest.update(path.relative_to(settings.BASE_DIR).as_posix().encode())
                digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


def provenance(path):
    mode = chat.provider()
    status = _git("status", "--porcelain")
    result = {
        "when": timezone.now().isoformat(),
        "commit": _git("rev-parse", "HEAD"),
        "uncommitted_changes": None if status is None else bool(status),
        "source_hash": _source_hash(),
        "questions": path.name,
        "questions_hash": hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16],
        "provider": mode,
    }
    if mode in chat.LANGUAGE_MODELS:
        result["model"] = settings.ASSISTANT_MODEL
    if mode == "ollama":
        result["context"] = settings.ASSISTANT_CONTEXT
        try:
            models = ollama._request("/api/tags").get("models", [])
            result["model_digest"] = next(
                (m.get("digest") for m in models
                 if m.get("name") in (settings.ASSISTANT_MODEL, f"{settings.ASSISTANT_MODEL}:latest")), None
            )
            result["ollama_version"] = ollama._request("/api/version").get("version")
        except ollama.OllamaError as error:
            result["ollama_error"] = str(error)
    return result


def interval(passed, total):
    """The 95% Wilson interval of a share, as percentages."""
    if not total:
        return None
    z, share = 1.96, passed / total
    middle = share + z * z / (2 * total)
    spread = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    return tuple(round(100 * (middle + sign * spread) / (1 + z * z / total)) for sign in (-1, 1))


def summary(runs, key):
    """Over repeated runs of one set. Repeats of a case are not independent cases, so the
    interval is on the number of cases, using each case's average."""
    outcomes = defaultdict(list)
    for run in runs:
        for item in run["results"]:
            if item.get(key) is not None:
                outcomes[item["id"]].append(bool(item[key]))
    if not outcomes:
        return None
    cases = len(outcomes)
    average = sum(sum(seen) / len(seen) for seen in outcomes.values())
    return {
        "cases": cases,
        "pass_percent": round(100 * average / cases),
        "interval_95": interval(average, cases),
        "same_outcome_every_run": sum(len(set(seen)) == 1 for seen in outcomes.values()),
        "unstable": sorted(case for case, seen in outcomes.items() if len(set(seen)) > 1),
    }
