"""Pure contracts shared by feature triage, composition and plan validation."""
import re

SYSTEMS = {"maven": "pom.xml"}
_MODULES = re.compile(
    r"\b(?:multi[- ]module|cross[- ]module|(?:multiple|several|all|across|flere|alle|tvers av)"
    r"(?:[ -]+(?:the|de|\d+|two|three|four|five|six|to|tre|fire|fem|seks|maven|gradle|jvm)){0,3}"
    r"[ -]+(?:modules|moduler|modulene)|"
    r"(?:add|create|introduce|opprett|lag|legg til)\s+(?:(?:a|en)\s+)?(?:new|ny)"
    r"(?:[ -]+(?:maven|gradle|jvm))?[ -]+(?:module|modul))\b", re.I)


def module_change(request):
    """The request asks for a new module or crosses module boundaries."""
    return bool(_MODULES.search(request))
