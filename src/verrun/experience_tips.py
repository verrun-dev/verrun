"""Fixed advice. Never render diagnostics, paths or prose from previous runs in a new prompt."""
from .core import STAGE_ROLES


# Fixed, language-agnostic guidance indexed by canonical error/stop code.
TIPS = {
    "syntax": (
        "Test compilation and imports",
        "Verify imports, symbol names and call signatures against the baseline files before returning new tests.",
        ("test_writer", "developer", "planner", "code_reviewer"),
    ),
    "green_failure": (
        "Combined check regressions",
        "Check boundary cases, return values and callers across all files in scope so every configured check passes together.",
        ("developer", "test_writer", "planner", "orchestrator", "code_reviewer"),
    ),
    "review_finding": (
        "Review defects and criteria",
        "Pair every acceptance criterion with direct test coverage and preserve error contracts across modified callers.",
        ("developer", "test_writer", "planner", "orchestrator", "code_reviewer"),
    ),
    "security_finding": (
        "Security boundary checks",
        "Enforce input validation, safe path handling and trust boundaries on every changed entry point.",
        ("developer", "planner", "orchestrator", "test_writer", "security_reviewer", "code_reviewer"),
    ),
    "red_correction": (
        "Failing test demonstration",
        "Assert the exact target behavior with the required regression marker so the test fails before the fix and passes after.",
        ("test_writer", "tester", "planner", "orchestrator"),
    ),
    "plan_revision": (
        "Plan completeness",
        "Declare every affected file within the approved scope, keep public signatures explicit and match each behavior change with a concrete test.",
        ("planner", "orchestrator", "architect", "tester"),
    ),
    "outside_scope": (
        "Complete file scope",
        "Include dependent callers and companion tests during refinement, and keep edits strictly within the approved file lists.",
        ("refiner", "planner", "orchestrator", "developer", "test_writer"),
    ),
    "refinement_scope": (
        "Valid scope and verification routes",
        "Keep test and implementation files separate and cite only configured checks or tests included in test_files.",
        ("refiner", "planner"),
    ),
    "refinement_format": (
        "Specification structure",
        "Include every required specification section heading and keep the title single-line within length limits.",
        ("refiner",),
    ),
    "writer_no_changes": (
        "Non-empty file edits",
        "Return concrete before/after edits that change the target behavior rather than repeating unchanged text.",
        ("developer", "test_writer", "documentation"),
    ),
    "test_source_missing": (
        "Existing test preservation",
        "Add new tests without modifying existing test lines unless exact test_updates were approved in refinement.",
        ("refiner", "test_writer"),
    ),
    "missing_evidence": (
        "Executed test evidence",
        "Match the project's test discovery naming rules so every new or modified test runs and records verification evidence.",
        ("refiner", "test_writer", "developer", "tester", "code_reviewer"),
    ),
    "invalid_model_answer": (
        "Exact schema and anchors",
        "Return a complete report and exact before/after blocks matching the current file text and required schema.",
        STAGE_ROLES,
    ),
}
