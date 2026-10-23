"""Every full page uses the same heading block, so the screens look alike."""

from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
# The sign-in screen is a centred box, and the receipt is laid out for printing.
EXCEPTIONS = {"registration/login.html", "sales/receipt.html"}
PAGES = sorted(
    path for path in TEMPLATES.rglob("*.html")
    if 'extends "base.html"' in path.read_text(encoding="utf-8")
    and path.relative_to(TEMPLATES).as_posix() not in EXCEPTIONS
)


@pytest.mark.parametrize("path", PAGES, ids=lambda path: path.relative_to(TEMPLATES).as_posix())
def test_page_uses_the_standard_heading(path):
    text = path.read_text(encoding="utf-8")
    assert '<div class="page-head">' in text
    assert text.count("<h1") == 1


@pytest.mark.parametrize("name", ["404.html", "500.html", "403_csrf.html"])
def test_error_pages_use_the_app_style(name):
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    assert "/static/app.css" in text and 'class="guest"' in text
