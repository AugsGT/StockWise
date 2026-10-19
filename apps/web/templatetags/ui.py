"""Small display helpers for templates."""

from django import template
from django.utils.html import format_html

register = template.Library()

# Colour of a status badge. Anything not listed stays grey.
COLOURS = {
    "good": {"ACTIVE", "COMPLETED", "POSTED", "APPROVED", "AVAILABLE", "RECEIVED", "SUCCESS", "OK"},
    "warn": {"DRAFT", "OPEN", "SUBMITTED", "CONFIRMED", "PARTIALLY_RECEIVED", "QUARANTINED", "MEDIUM",
             "DISCONTINUED"},
    "bad": {"CANCELLED", "REVERSED", "EXPIRED", "FAILED", "REJECTED", "HIGH"},
}


@register.filter
def words(value):
    """PARTIALLY_RECEIVED -> Partially received."""
    return str(value if value is not None else "").replace("_", " ").capitalize()


@register.filter
def badge(value):
    colour = ""
    for name, values in COLOURS.items():
        if str(value) in values:
            colour = name
    return format_html('<span class="badge {}">{}</span>', colour, words(value))
