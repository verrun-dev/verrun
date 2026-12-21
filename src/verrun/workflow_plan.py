"""PlanRound for the task workflow."""
from . import openapi
from .core import Blocked, require
from .intake import unapproved_modified_files, unapproved_new_files, changed_existing_test_lines, plan_file_conflicts
from .core import derived_owner
from .rules import shown_finding
from .rules import blocking_findings
from .workflow_context import REREVIEW_EARLIER

TEST_LINES_RULE = ("The test writer only adds lines to existing test files and keeps every existing test line "
                   "unchanged, so it cannot carry out this plan.")


class PlanRound:
    def stop_for_decisions(self, reviews, what="plan review"):
        """Stops the task for the owner when every blocking finding of the round has origin decision: no plan can
        resolve it. Nothing is started, counted or called."""
        found = [(role, item) for role in self.review_roles() if role in reviews
                 for item in blocking_findings(reviews[role])]
        if not found or any(item.get("origin") != "decision" for _, item in found):
            return
        if any(review["verdict"] != "APPROVED" and not blocking_findings(review) for review in reviews.values()):
            return  # a reviewer without a blocking finding still leads to a revision
        listing = "; ".join(f"[{role}: {shown_finding(item)}]" for role, item in found)
        raise Blocked(f"The {what} has blocking finding(s) that only the owner can settle: {listing}. No plan "
                      f"revision was started or counted and no model call was made.\n{self.owner_next()}")

    def stop_on_contradiction(self, reviews):
        """Stops the task for the owner when the plan is byte for byte the plan of the round before and a reviewer
        repeats one of their own blocking findings. Nothing is started, counted or called."""
        earlier = self.data.get(REREVIEW_EARLIER)
        if not earlier or (earlier.get("plan") or {}).get("sha256") != self.data["plan"]["sha256"]:
            return
        found = [(role, item) for role in self.review_roles() if role in reviews
                 for item in blocking_findings(reviews[role])
                 if item["text"] in ((earlier.get("findings") or {}).get(role) or [])]
        if not found:
            return
        listing = "; ".join(f"[{role}: {shown_finding(item)}]" for role, item in found)
        raise Blocked(f"The plan is identical to the one before and a reviewer repeats the finding: {listing}. "
                      f"This is a contradiction the planner cannot resolve. No plan revision was started or "
                      f"counted and no model call was made.\n{self.owner_next()}")

    def require_plan_in_scope(self):
        """Stops a plan that creates or modifies a file outside the approved scope, or that replaces or removes
        existing test lines, before any reviewer is called."""
        tests, implementation = self.task.get("test_files") or [], self.task.get("implementation_files") or []
        approved = [*tests, *implementation]
        plan = self.read_artifact(self.data["plan"])
        declared = self.declared_files()
        if declared is not None:
            self.stop_on_declared_files(declared, tests, implementation, approved)
            return
        outside = unapproved_new_files(self.root, plan, approved)
        require(not outside,
                f"The plan creates {', '.join(outside)}, which {'is' if len(outside) == 1 else 'are'} not among the "
                f"files approved for this task ({', '.join(approved) or 'none'}). No review was started. Add "
                f"{'it' if len(outside) == 1 else 'them'} to the scope in the specification and run "
                f"approve {self.task['id']} --baseline, or cancel the task.")
        modified = unapproved_modified_files(self.root, plan, approved)
        shown = ["".join(c if c.isprintable() else "?" for c in path[:200]) for path in modified]
        require(not modified,
                f"The plan modifies {', '.join(shown)}, which {'is' if len(modified) == 1 else 'are'} not among the "
                f"files approved for this task ({', '.join(approved) or 'none'}). No review was started. Add "
                f"{'it' if len(modified) == 1 else 'them'} to the scope in the specification and run "
                f"approve {self.task['id']} --baseline, or cancel the task.")
        changed = [path for path in changed_existing_test_lines(self.root, plan, tests) if not self.test_updates(path)]
        shown = ["".join(c if c.isprintable() else "?" for c in path[:200]) for path in changed]
        require(not changed,
                f"The plan replaces or removes existing test lines in {', '.join(shown)}. {TEST_LINES_RULE} "
                f"No review was started. {self.test_lines_ways()}")

    def test_lines_ways(self):
        key = self.task["id"]
        return ("For existing test lines: either say in the specification which of them must change and run "
                f"approve {key} --baseline, so that a new refinement lists the exact lines for your approval, or make "
                f"the small test change in a commit of your own and run approve {key} --baseline, or change the specification so the plan only adds tests and run "
                f"approve {key} --baseline, or cancel the task.")

    def stop_on_declared_files(self, declared, tests, implementation, approved):
        """Stops, naming every conflict of the plan's declaration in one message, before any reviewer is called."""
        require(all(not openapi.writable(self.cfg, entry["path"]) or entry["change"] == "modify"
                    for entry in declared), "OpenAPI contracts require a modify plan with exact anchors")
        outside, test_lines, empty = plan_file_conflicts(self.root, declared, tests, implementation,
                                                         {item["path"] for item in self.test_updates()})
        if not (outside or test_lines or empty):
            return
        shown = lambda paths: ", ".join("".join(c if c.isprintable() else "?" for c in path[:200]) for path in paths)
        key, reasons, ways = self.task["id"], [], []
        if outside:
            many = len(outside) > 1
            owners = [f"{shown([path])} is written by derived {owner}" for path in outside
                      if (owner := derived_owner(self.cfg, path))]
            reasons.append(f"The plan declares {shown(outside)}, which {'are' if many else 'is'} not among the files "
                           f"approved for this task ({', '.join(approved) or 'none'})."
                           + (f" {'; '.join(owners)}: declare the files it follows from instead." if owners else ""))
            ways.append(f"For files outside the scope: add {'them' if many else 'it'} to the scope in the "
                        f"specification and run approve {key} --baseline, or cancel the task.")
        if test_lines:
            reasons.append(f"The plan declares a change to existing test lines in {shown(test_lines)}. {TEST_LINES_RULE}")
            ways.append(self.test_lines_ways())
        if empty:
            reasons.append("The plan declares no file it writes.")
            ways.append(f"For the empty declaration: change the specification or the plan input, then run "
                        f"approve {key} --baseline, or cancel the task.")
        raise Blocked(" ".join([*reasons, "No review was started.", *ways]))

    def declared_files(self):
        """The files the current plan declares, or None without a declaration that belongs to this plan."""
        record, plan = self.data.get("plan_files"), self.data.get("plan")
        if not record or not plan or record.get("plan_sha256") != plan.get("sha256"):
            return None
        return record["files"]

    def set_plan(self, item):
        self.data["plan"] = item["artifact"]
        if item.get("plan_files") is None:
            self.data.pop("plan_files", None)
        else:
            self.data["plan_files"] = {"plan_sha256": item["artifact"]["sha256"], "files": item["plan_files"]}
        self.write_context()
        self.data["approvals"].pop("plan", None)
        self.data["approvals"].pop("final", None)
        self.data["reviews"].pop("rereview", None)
        self.data.pop("plan_review_round", None)
        self.data.pop(REREVIEW_EARLIER, None)
