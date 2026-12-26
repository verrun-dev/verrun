"""Base exception types and assertions shared across Verrun."""


class VerrunError(Exception):
    pass


class Blocked(VerrunError):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)
