"""Route clearly large features through the composer without billing small requests for a size estimate."""
import re

from ..core import require
from ..feature_plan import OWNER_FILES


_FILE = re.compile(r"(?<![\w.-])(?:[\w.-]+/)+[\w.-]+\.[a-zA-Z0-9]{1,12}(?![\w.-])")
_COUNT = re.compile(r"\b(\d{1,6})[ -]*(?:files?|filer(?:s)?)\b", re.I)
_MODULES = re.compile(
    r"\b(?:multi[- ]module|cross[- ]module|(?:multiple|several|all|across|flere|alle|tvers av)"
    r"(?:[ -]+(?:the|de|\d+|two|three|four|five|six|to|tre|fire|fem|seks|maven|gradle|jvm)){0,3}"
    r"[ -]+(?:modules|moduler|modulene)|"
    r"(?:add|create|introduce|opprett|lag|legg til)\s+(?:(?:a|en)\s+)?(?:new|ny)"
    r"(?:[ -]+(?:maven|gradle|jvm))?[ -]+(?:module|modul))\b", re.I)


def needs_plan(request):
    """Stay on the ordinary path unless the request explicitly spans modules or a large file set."""
    return (bool(_MODULES.search(request)) or any(int(n) > OWNER_FILES for n in _COUNT.findall(request))
            or len(set(_FILE.findall(request))) > OWNER_FILES)


def _options(args):
    unsupported = ("max_calls", "ask_at", "check", "no_check", "describe", "depends_on", "requires_source",
                   "priority", "json", "plan", "prepare", "draft_plan", "resume")
    flags = ["--" + key.replace("_", "-") for key in unsupported if getattr(args, key, None)]
    if getattr(args, "interactive", None) is False:
        flags.append("--non-interactive")
    require(not flags, "Multi-part features use an interactive plan and per-part budgets. Remove " + ", ".join(flags))
    require(args.kind in ("feature", "refactor"), "Use feature or refactor for a multi-part request")
