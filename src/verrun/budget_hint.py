"""Read-only explanations of model call limits. No call reservations or approvals."""
from dataclasses import dataclass
import re

CALL_LIMIT = re.compile(r"Model call limit reached: (\d+) of (\d+) used")
EXTRA_CALLS = re.compile(r"Waiting for your yes to (\d+) model call")


def refused_calls(batch, stage, candidate):
    """Only an intact reservation for this candidate and checkpoint is evidence of round size."""
    if not isinstance(batch, dict) or batch.get("stage", "FINAL_REVIEW") != stage:
        return None
    calls = batch.get("calls")
    if type(calls) is int and calls > 0 and candidate and batch.get("candidate") == candidate:
        return calls
    return None


@dataclass(frozen=True)
class BudgetStop:
    used: int
    needed: int | None
    cap: int | None = None
    reserved: int = 0

    def explanation(self):
        text = f"N is the most calls the task may use in all. It has used {self.used}."
        if self.needed:
            text += f" It needs {self.needed} more."
        if self.reserved:
            text += f" Already approved within that count: {self.reserved}."
        if self.cap is not None:
            text += f" Current limit: {self.cap}. This round needs a total of at least {self.used + self.needed} calls."
        return text + " Raising the limit is your decision."


def stop(reason, total, limit, estimate, batch=None):
    """Resolve a limit stop lazily. Owner approval alone is not a budget stop."""
    if match := CALL_LIMIT.search(reason):
        used, cap = map(int, match.groups())
        needed, refused = estimate()
        if refused and used == total and cap == limit and used <= cap < used + needed:
            return BudgetStop(used, needed, cap)
        return BudgetStop(used, needed)
    if (match := EXTRA_CALLS.match(reason)) and limit is not None:
        calls, refused = estimate()
        requested = int(match.group(1))
        if refused and batch and "reserved" in batch:
            reserved = batch["reserved"]
            if (type(reserved) is int and reserved >= 0 and batch.get("used") == total
                    and batch.get("limit") == limit and requested == calls and total + reserved + calls > limit):
                return BudgetStop(total, calls + reserved, limit, reserved)
            refused = False
        needed = max(requested, calls or 0)
        if total + needed > limit:
            exact = refused and needed == calls and total <= limit
            return BudgetStop(total, needed, limit if exact else None)
    return None
