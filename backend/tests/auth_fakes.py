"""Test-only bearer validator. Never configure this module in production."""
from uuid import UUID

from app.auth import TokenValidationError

_test_users: dict[str, UUID] = {}


def register_test_token(token: str, user_id: UUID) -> None:
    _test_users[token] = user_id


def clear_test_tokens() -> None:
    _test_users.clear()


def validate_test_token(token: str) -> UUID:
    try:
        return _test_users[token]
    except KeyError:
        raise TokenValidationError from None
