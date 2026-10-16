"""Read-only stocktake figures."""

from apps.core.errors import NotFound
from apps.stocktake.models import StocktakeSession

# Open sessions are not shown, so that counting stays blind.
REPORTABLE = [StocktakeSession.SUBMITTED, StocktakeSession.APPROVED]


def discrepancies(session_id=None, only_nonzero=True):
    """(session, lines) of a submitted or approved stocktake; the latest by default."""
    sessions = StocktakeSession.objects.filter(status__in=REPORTABLE)
    session = sessions.filter(id=session_id).first() if session_id else sessions.first()
    if session is None:
        raise NotFound("No submitted or approved stocktake found.")
    lines = [
        line for line in session.lines.select_related("product", "batch")
        if not only_nonzero or line.variance
    ]
    return session, lines
