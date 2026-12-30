"""How strict a verified run is: one named profile, or gates the owner picks one by one.

The owner writes a `[strictness]` table in the project file. `resolve` turns it into `Gates`, a plain
value every later decision reads. Nothing here opens a file, asks at a terminal or calls a model, and no
other module needs an `if strict:` of its own: it asks `Gates` one question and acts on the answer.

    [strictness]
    profile = "flow"          # "flow", "standard" or "strict"; "standard" when the table names none
    review = "cross-provider" # any gate named here replaces the profile's value

A gate changes how much the owner is asked and how much proof a task must show. It never changes what
keeps a run safe: FLOOR lists what no profile and no gate can switch off, and `resolve` refuses a table
that names one of them.

A project without the table has made no choice: the engine then behaves as it did before profiles, and
the caller does not resolve anything. Every profile, "standard" too, is a choice. "standard" keeps the
final approval for the owner, so a run with --auto and nobody at the terminal stops there.
"""
from dataclasses import asdict, dataclass, fields

from ..kernel.errors import require

APPROVALS = ("autonomous", "guided", "manual")           # loosest first
PLANNING = ("off", "plan", "reviewed-plan")
VERIFICATION = ("green", "preserve", "red")
REVIEW = ("none", "same-provider", "cross-provider")
CHOICES = {"approvals": APPROVALS, "planning": PLANNING, "verification": VERIFICATION, "review": REVIEW}

# The engine's own ceilings: 16 files in each list of a scope, and 5 changed places in existing tests.
FILE_CEILING = 32
TEST_UPDATE_CEILING = 5
LIMITS = {"max_files": (1, FILE_CEILING), "max_test_updates": (0, TEST_UPDATE_CEILING)}
SWITCHES = ("allow_skipped_tests", "require_changelog")

# Never a gate. A table that names one is refused, so a typo cannot read as a disabled protection.
FLOOR = {
    "safe_path": "writes stay inside the approved files of the project",
    "protected_paths": ".git, .verrun and .env files are never written by a task",
    "redact": "credentials are removed from everything saved, logged or sent to a model",
    "checkpoints": "every step is saved so an interrupted run resumes from a known state",
    "max_calls": "a run stops at its limit of model calls",
    "no_hidden_merge": "nothing is merged into the owner's branch or pushed without the owner",
}


@dataclass(frozen=True)
class Gates:
    """The strictness of one project, resolved. `profile` is "custom" once a gate differs from its profile."""
    profile: str
    approvals: str            # who says yes: the owner at each point of ask_at, at the last one, or the run
    planning: str             # no plan stage, a plan, or a plan two independent reviewers approved
    verification: str         # the weakest proof a task may show: green only, preserve, or red then green
    review: str               # who reviews the candidate
    max_files: int            # the largest scope the run approves without asking the owner
    max_test_updates: int     # changed places in existing tests the run approves without asking
    allow_skipped_tests: bool
    require_changelog: bool
    base: str                 # the profile the table named
    overrides: tuple = ()     # gates the table set to another value than that profile has

    def ask_at(self):
        """The approvals the owner gives, in the names `[verrun] ask_at` and `--ask-at` use.

        "plan" is a point only when a plan is required, because asking there also requires a pipeline with
        a plan. With planning "off", a plan the refiner chose on its own is therefore not asked about.
        """
        if self.approvals == "autonomous":
            return ()
        if self.approvals == "guided":
            return ("final",)
        return ("scope", "final") if self.planning == "off" else ("scope", "plan", "final")

    def plan_required(self):
        return self.planning != "off"

    def plan_reviews_required(self):
        return self.planning == "reviewed-plan"

    def accepts_verification(self, mode):
        """Whether a task may prove itself with `mode`. A stricter proof than the gate is always accepted."""
        return mode in VERIFICATION and VERIFICATION.index(mode) >= VERIFICATION.index(self.verification)

    def accepts_pipeline(self, pipeline):
        """Whether a `[pipelines.NAME]` table gives at least the plan and the independence this asks for."""
        if self.plan_required() and not pipeline.get("plan", True):
            return False
        return self.review != "cross-provider" or pipeline.get("independence") == "provider"

    def as_dict(self):
        value = asdict(self)
        value["overrides"] = list(self.overrides)
        return value


def _profile(name, **gates):
    return Gates(profile=name, base=name, **gates)


PROFILES = {
    # Few questions: the run approves its own scope, plan and candidate inside the limits below.
    "flow": _profile("flow", approvals="autonomous", planning="off", verification="green",
                     review="same-provider", max_files=FILE_CEILING, max_test_updates=TEST_UPDATE_CEILING,
                     allow_skipped_tests=False, require_changelog=False),
    # The owner sees the candidate, large scopes and changed tests, and another provider reviews. The refiner
    # still routes a task of low risk past the plan stage, so no plan and no failing test is required here.
    "standard": _profile("standard", approvals="guided", planning="off", verification="green",
                         review="cross-provider", max_files=15, max_test_updates=0,
                         allow_skipped_tests=False, require_changelog=False),
    # Every approval is the owner's, and every task shows a failing test first.
    "strict": _profile("strict", approvals="manual", planning="reviewed-plan", verification="red",
                       review="cross-provider", max_files=15, max_test_updates=0,
                       allow_skipped_tests=False, require_changelog=True),
}
DEFAULT = "standard"
GATES = tuple(f.name for f in fields(Gates) if f.name not in {"profile", "base", "overrides"})


def resolve(table=None):
    """Gates for a `[strictness]` table. An empty table gives the standard profile."""
    table = {} if table is None else table
    require(isinstance(table, dict), "[strictness] is a table")
    for key in table:
        require(key not in FLOOR, f"[strictness] cannot change {key}: {FLOOR.get(key)}. No profile turns it off")
        require(key == "profile" or key in GATES,
                f"Unknown [strictness] setting {key}. Use profile, {', '.join(GATES)}")
    base = table.get("profile", DEFAULT)
    require(isinstance(base, str) and base in PROFILES,
            f"[strictness] profile is one of {', '.join(PROFILES)}")
    chosen = asdict(PROFILES[base])
    overrides = []
    for key, value in table.items():
        if key == "profile":
            continue
        _check(key, value)
        if chosen[key] != value:
            chosen[key] = value
            overrides.append(key)
    chosen.update(profile="custom" if overrides else base, base=base, overrides=tuple(sorted(overrides)))
    gates = Gates(**chosen)
    require(gates.review != "none" or gates.approvals != "autonomous",
            '[strictness] review = "none" needs approvals = "guided" or "manual": '
            "with no reviewer and no owner, nobody but the writer would have seen the change")
    require(not gates.plan_reviews_required() or gates.review != "none",
            '[strictness] planning = "reviewed-plan" needs a reviewer: set review to "same-provider" or "cross-provider"')
    return gates


def _check(key, value):
    if key in CHOICES:
        require(isinstance(value, str) and value in CHOICES[key],
                f"[strictness] {key} is one of {', '.join(CHOICES[key])}")
    elif key in LIMITS:
        low, high = LIMITS[key]
        require(isinstance(value, int) and not isinstance(value, bool) and low <= value <= high,
                f"[strictness] {key} is a whole number from {low} to {high}")
    else:
        require(isinstance(value, bool), f"[strictness] {key} is true or false")


def at_least(gates, other):
    """Whether `gates` asks for at least as much as `other` in every gate.

    A team file sets the least a project accepts; a personal file or a command may then only tighten it.
    """
    ordered = all(CHOICES[key].index(getattr(gates, key)) >= CHOICES[key].index(getattr(other, key))
                  for key in CHOICES)
    return (ordered and gates.max_files <= other.max_files
            and gates.max_test_updates <= other.max_test_updates
            and (other.allow_skipped_tests or not gates.allow_skipped_tests)
            and (gates.require_changelog or not other.require_changelog))
