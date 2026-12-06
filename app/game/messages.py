from app.game.events import Message
from app.models import Round, RoundQuestion
from app.rooms.rules import QUESTIONS_PER_GAME


def seats(room: Round) -> Message:
    return {"type": "seats", "seats_taken": room.seats_taken, "size": room.size}


def ready() -> Message:
    return {"type": "ready"}


def countdown(starts_in_ms: int) -> Message:
    return {"type": "countdown", "starts_in_ms": starts_in_ms}


def question(item: RoundQuestion, window_ms: int, remaining_ms: int) -> Message:
    return {
        "type": "question",
        "position": item.position,
        "total": QUESTIONS_PER_GAME,
        "text": {"en": item.text_en, "bn": item.text_bn},
        "options": {"en": item.options_en, "bn": item.options_bn},
        "window_ms": window_ms,
        "remaining_ms": remaining_ms,
    }


def answer_result(position: int, outcome: str) -> Message:
    return {
        "type": "answer_result",
        "position": position,
        "accepted": outcome == "accepted",
        "reason": None if outcome == "accepted" else outcome,
    }


def removed() -> Message:
    return {"type": "removed"}


def finished() -> Message:
    return {"type": "finished"}


def cancelled(reason: str) -> Message:
    return {"type": "cancelled", "reason": reason}


def problem(code: str) -> Message:
    return {"type": "error", "code": code}


TERMINAL_TYPES = frozenset({"finished", "cancelled"})
