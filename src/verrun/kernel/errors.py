"""Base exception types and assertions shared across Verrun."""


class VerrunError(Exception):
    pass


class Blocked(VerrunError):
    """Stopped safely at a gate, policy check or unanswered dependency."""

    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


def require(condition, message, *, code=None):
    if not condition:
        raise Blocked(message, code=code)
