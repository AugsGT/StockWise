"""Looks for figures in a model's reply that are not in the data it was given.

This is a safeguard, not a proof: a figure can be real and still be described wrongly,
and numbers written as words are not checked. The tables shown with an answer are the
authoritative figures.
"""

import re
from decimal import ROUND_HALF_UP, Decimal

from apps.core import clock

WARNING = "Some figures in this text could not be matched to the data. Rely on the tables."

THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
LIST_MARKER = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")
ORDINAL = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
# In a reply, digits that follow a letter are part of a name or code, such as A4.
IN_REPLY = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?")
ANYWHERE = re.compile(r"\d+(?:\.\d+)?")


def _collect(value, found):
    """Every number in the data, whatever it is part of. Record numbers are left out, so
    that an id cannot excuse an invented figure."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "definitions" or key == "id" or str(key).endswith(("_id", "_ids")):
                continue
            _collect(str(key), found)
            _collect(item, found)
    elif isinstance(value, list):
        found.add(Decimal(len(value)))
        for item in value:
            _collect(item, found)
    elif isinstance(value, str):
        found.update(Decimal(text) for text in ANYWHERE.findall(THOUSANDS.sub("", value)))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        found.add(abs(Decimal(str(value))))


def unmatched(reply, used, question=""):
    """The numbers in `reply` that are not in the tool results, their arguments, the
    question or today's date. A figure may be rounded to fewer places than the data has."""
    known = set()
    _collect(str(clock.today()), known)
    _collect(question, known)
    for call in used:
        _collect(call["arguments"], known)
        _collect(call["result"], known)

    text = ORDINAL.sub(" ", LIST_MARKER.sub(" ", THOUSANDS.sub("", reply)))
    missing = []
    for written in IN_REPLY.findall(text):
        number = Decimal(written)
        places = Decimal(1).scaleb(number.as_tuple().exponent)
        if number in known:
            continue
        if not any(_rounded(value, places) == number for value in known):
            missing.append(written)
    return missing


def _rounded(value, places):
    # Very long numbers, such as barcodes, cannot be quantized and are not rounded.
    if value.adjusted() > 20:
        return value
    return value.quantize(places, rounding=ROUND_HALF_UP)
