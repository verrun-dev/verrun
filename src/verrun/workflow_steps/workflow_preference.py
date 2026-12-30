"""Apply a checkout preference after the refiner has supplied the facts. Never grant approval."""
from ..intake import allows_multiple_test_folders
from ..kernel.config_primitives import module_for
from ..policy.workflow_choice import resolve, RISKS


def apply(cfg, task, detail):
    # Leave malformed answers to the normal validator. Never repair a missing field by supplying a preference.
    recommended = detail.get("pipeline")
    if (not isinstance(recommended, str) or recommended not in cfg["pipelines"]
            or detail.get("risk") not in RISKS or detail.get("outcome") != "ready"):
        return detail
    tests = detail.get("test_files")
    multiple = (detail.get("verification", "red") == "red" and isinstance(tests, list)
                and not allows_multiple_test_folders(cfg["quality"])
                and len({module_for(cfg["quality"], path) for path in tests if isinstance(path, str)}) > 1)
    choice = resolve(cfg, task["kind"], risk=detail["risk"], deletes=bool(detail.get("delete_files")),
                     test_updates=bool(detail.get("test_updates")), ask_at=("plan",) if multiple else ())
    return {**detail, "pipeline": choice.pipeline}
