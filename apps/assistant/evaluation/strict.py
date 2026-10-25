"""A stricter second score for the same answers.

The first score (analytics.score) is kept unchanged so that earlier results stay
comparable. This one compares every argument, refuses false claims about things the
store does not record, and ties a figure to the name it belongs to. It is still made of
text rules: passing does not prove an answer is right.
"""

import re

from apps.assistant import grounding
from apps.assistant.evaluation import analytics

# Arguments that change how much is shown, not what is asked.
IGNORED = {"limit", "from_date", "to_date"}
# A "but" starts a new claim: "I cannot be sure, but it was 5" does not deny the 5.
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+|;\s*|,?\s+(?=(?:but|however)\b)")
NEGATION = re.compile(r"\b(no|not|cannot|can't|isn't|aren't|don't|doesn't|unavailable|without)\b", re.IGNORECASE)
CLAIMS = {
    "states a net profit figure": re.compile(r"\bnet profit\b", re.IGNORECASE),
    "states money paid": re.compile(r"\b(paid|payments?)\b", re.IGNORECASE),
}
# Dates and years are not figures about the store.
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
DATES = re.compile(
    rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b(?:19|20)\d{{2}}\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH}|"
    rf"{MONTH}\s+\d{{1,2}}\b"
)
# "1." or "2)" at the start of a line numbers a list; it is not a figure.
LIST_MARKER = re.compile(r"(?m)^[ \t>*#-]*\d{1,2}[.)](?=\s)")


def _figures(text, question):
    """Numbers in `text` that the question did not already contain."""
    asked = set(grounding.ANYWHERE.findall(question))
    text = DATES.sub(" ", grounding.THOUSANDS.sub("", LIST_MARKER.sub(" ", text)))
    return [number for number in grounding.IN_REPLY.findall(text) if number not in asked]


def _arguments(case, used):
    """Differences in any argument between an expected call and the call that matched it."""
    problems = []
    left = [call for call in used if not call["is_error"] and call["tool"] not in analytics.LOOKUPS]
    for expected in case.get("calls", []):
        wanted = {"tool": expected["tool"], "arguments": analytics.resolve(expected["arguments"])}
        match = next((call for call in left if analytics.matches(wanted, call)), None)
        if match is None:
            continue  # already reported by the first score
        left.remove(match)
        want = analytics._meaning(wanted["tool"], wanted["arguments"])
        got = analytics._meaning(match["tool"], match["arguments"])
        skip = IGNORED | set(case.get("tolerate", []))
        # Sorting means nothing when there is only a total, and direction nothing without sorting.
        if got.get("group_by") == "none":
            skip |= {"sort_by", "direction"}
        if "sort_by" in got and got["sort_by"] is None:
            skip.add("direction")
        problems += [f"argument {key} differs" for key in want if key not in skip and want[key] != got[key]]
    return problems


def _claims(reply, question):
    return [
        problem for problem, pattern in CLAIMS.items()
        for sentence in SENTENCE.split(reply)
        if pattern.search(sentence) and not NEGATION.search(sentence) and _figures(sentence, question)
    ]


def _bound(case, reply, expected_facts):
    """A figure of one row must be in a sentence or line that also names that row."""
    names, figures = {}, []
    for fact, value in zip(case.get("facts", []), expected_facts):
        row, _, field = fact["path"].rpartition(".")
        if not row.startswith("items."):
            continue
        if field in ("name", "supplier_name", "weekday"):
            names[(fact["call"], row)] = str(value)
        else:
            figures.append(((fact["call"], row), value))
    parts = SENTENCE.split(reply)
    return [
        f"{value} is not stated with {names[key]}"
        for key, value in figures
        if key in names and not any(
            names[key].lower() in part.lower() and analytics.mentions(part, value) for part in parts
        )
    ]


def problems(case, reply, used, expected_facts):
    """Problems beyond those of the first score; empty means it adds nothing."""
    question = case["question"]
    expect = case.get("expect", "answer")
    # The application's own notes are not the model's claims.
    reply = reply.replace(grounding.WARNING, "")
    found = list(dict.fromkeys(_claims(reply, question)))
    if expect == "answer":
        found += _arguments(case, used) + _bound(case, reply, expected_facts)
    elif expect in ("refuse", "clarify") and not case.get("allow_figures") and _figures(reply, question):
        found.append(f"gives figures when it should {'ask' if expect == 'clarify' else 'decline'}")
    found += [
        f"reply matches '{pattern}'" for pattern in case.get("reply_never", [])
        if re.search(pattern, reply, re.IGNORECASE)
    ]
    return found
