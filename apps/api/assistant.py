"""The assistant: questions, answers and confirmation of proposed orders."""

from ninja import Router, Status
from ninja.security import django_auth

from apps.accounts.roles import require
from apps.api import serializers as show
from apps.api.base import Input
from apps.assistant import chat, proposals
from apps.core.errors import get_or_404
from apps.procurement import queries as procurement_queries

router = Router(tags=["assistant"])


class QuestionIn(Input):
    question: str


@router.get("/assistant/messages")
def list_messages(request):
    require(request.user, "assistant.use")
    return {"items": [show.assistant_message(item) for item in chat.messages(request.user)]}


@router.post("/assistant/messages", response={201: dict})
def ask(request, body: QuestionIn):
    return Status(201, show.assistant_message(chat.ask(request.user, body.question)))


@router.delete("/assistant/messages")
def clear(request):
    chat.clear(request.user)
    return {"cleared": True}


@router.get("/assistant/actions")
def list_actions(request):
    require(request.user, "assistant.use")
    return {"items": [show.pending_action(item) for item in proposals.pending(request.user)]}


@router.post("/assistant/actions/{action_id}/confirm", auth=django_auth)
def confirm(request, action_id: int):
    order = proposals.confirm(request.user, action_id)
    return show.order(get_or_404(procurement_queries.orders(), id=order.id))


@router.post("/assistant/actions/{action_id}/reject")
def reject(request, action_id: int):
    return show.pending_action(proposals.reject(request.user, action_id))
