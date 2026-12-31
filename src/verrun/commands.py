"""Argument definitions shared by the CLI and the controller."""
import argparse
import sys
from pathlib import Path
from . import __version__, ui
from .cli import cli
from .display import VIEWERS
from .intake import KINDS, PRIORITIES
from .providers import ADAPTERS
from .suggest_menu import ACCEPTED as SUGGEST_MAX, SHOWN as SUGGEST_DEFAULT

HELP = """\
Verrun: from one sentence to a tested, reviewed change you approve. Automate the work, keep the control.

Two commands to remember: feature starts a change and status shows what to do next.

One task from start to finish:
  init                        set up this project once
  feature "what you want"     in a terminal, confirm checks and the call limit for an automatic run
  status                      see whether you need to act
  resume ID --auto            continue if status allows it
  diff ID                     inspect the result before you integrate it

An interrupted model call needs your confirmation in a terminal with resume ID, without --auto.
Your working branch stays in place. Verrun leaves merging and pushing to you.

Everyday:
  new [KIND] "..."      step by step for a feature (default), bug, improvement, refactor, docs or security
  new bug "..." --auto  automatic approvals for a bug within your project rules
  status [ID]           all tasks or just one
  resume ID             continue with manual approvals
  diff ID               the change, in the terminal or with --open in your diff viewer
  commit ID             the approved change as one local commit on verrun/ID

First time on this machine:
  setup                 check the tools and write your personal settings
  doctor                what is installed and what is missing
  config                show or change a personal setting
  models                which model runs which role

Step by step, instead of answering the questions of new:
  refine ID   show ID   approve ID   plan ID   review-plan ID   run ID

More:
  suggest [KIND]        up to three choices in one call, or up to five with --limit 5
  feature SPEC.md       start from Markdown or a description, optionally with --name TITLE
  refactor SPEC.md      same automatic workflow for a refactoring
  feature --plan FILE   preview a JSON plan, or add --auto to run in a private clone
  feature --resume      continue the only unfinished feature, or give its title, slug or ID
  rename ID "Title"     change a local feature title and keep the same branch
  check                 the build checks on the working tree, without a model call or a task
  intake FILE           register a task from a text or Markdown file
  list   backlog        every task on one line; the historical findings
  lessons               what earlier tasks taught this project, and how to leave it out
  findings              import scanner results, inspect a finding, or register a remediation task
  report ID             the result, its checks, approvals and measurements (--compare-commit SHA)
  reverify ID           create a new immutable verification attempt (--from-commit SHA)
  worktree ID           the candidate as a folder for your IDE
  serve --stdio         JSON-RPC task status, events, diffs and approvals for an IDE
  run-all --isolated    run open tasks in order with offline OS isolation
  pause ID   cancel ID   close ID --delivered-by-hand

Every command takes --help. Model calls need your yes; the build checks, Git and reports never call a model.
"""

AUTO_HELP = ("ask once at the terminal to run build checks before the first model call, then automate "
             "approvals through a local commit on verrun/ID. Unattended checks require OS isolation. "
             "A change of existing test lines is asked of the owner at a terminal and stops the run elsewhere.")

CHECKPOINTS = {"scope": "baseline", "plan": "plan", "final": "final"}
DEFAULT_BUDGET = "calculated from the route and correction limits"
MAX_CALLS_HELP = ("in an automatic run: total model calls for the task including prior calls, retries and "
                  f"corrections. The default is {DEFAULT_BUDGET}.")


class CommandParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Python 3.14+ would otherwise apply its own palette before the terminal renderer.
        self.color = False

    def print_help(self, file=None):
        if (file is not None and file is not sys.stdout) or not ui.terminal() or ui.in_ci():
            return super().print_help(file)
        print(ui.help_panel(self.format_help()), file=file)


def interactive_help():
    """Only the controller's static help is structured here. Examples are not runnable commands."""
    if not ui.enabled():
        return HELP
    lines = []
    for line in HELP.split("\n"):
        if line.endswith(":"):
            line = ui.heading(line)
        elif line.startswith("  "):
            word, gap, rest = line[2:].partition(" ")
            line = "  " + ui.heading(word) + gap + rest
        lines.append(line)
    return "\n".join(lines)


def automatic_options(sub):
    sub.add_argument("--auto", action="store_true", help=AUTO_HELP)
    sub.add_argument("--ask-at", action="append", choices=tuple(CHECKPOINTS),
                     help="in an automatic run, ask you at this approval in a terminal. Repeat to choose more. "
                          "Choosing plan requires a pipeline with a plan stage.")


class Version(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        label = f"verrun {__version__}"
        if option_string == "--version-details" or ui.terminal():
            from .cli_commands.engine_version import details
            label += f" ({details()})"
        print(label)
        parser.exit()


def build_parser():
    parser = CommandParser(prog=cli(), usage=f"{cli()} COMMAND [options]", description=interactive_help(),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", "--version-details", action=Version, nargs=0,
                        help="show version and exit. Use --version-details to include engine and policy details in pipes")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND", prog=cli(),
                                     help=argparse.SUPPRESS)
    technical = "also show hashes, paths and timings"
    machine = "print one JSON document instead of text"
    server = commands.add_parser("serve", help="serve task status, events, diffs and approval previews")
    server.add_argument("--stdio", action="store_true", required=True)
    server.add_argument("--read-only", action="store_true",
                        help="serve only versioned task summaries, events and check counts")
    sub = commands.add_parser("init", help="read the repository you are in and prepare it for Verrun")
    sub.add_argument("--verbose", action="store_true", help="list files and command references during terminal discovery")
    sub.add_argument("--accept-proposal", action="store_true",
                     help="write a single proposed build configuration without asking. Multiple matches require "
                          "a choice in a terminal. The proposal is printed first and no check runs")
    sub.add_argument("--review-checks", action="store_true",
                     help="show how the accepted checks in .verrun/verrun.toml differ from what init proposes today, "
                          "and change them only with a yes. Runs no command of the project and calls no model")
    sub.add_argument("--json", action="store_true", help="with --review-checks: print the differences as one JSON "
                                                         "document and never ask")
    setup_parser = commands.add_parser("setup", help="check this machine and create personal settings")
    setup_parser.add_argument("--provider", choices=sorted(ADAPTERS),
                              help="use one signed-in provider for every role, with separate review sessions")
    doctor = commands.add_parser("doctor", help="check tools, providers and configuration")
    doctor.add_argument("--json", action="store_true", help=machine)
    doctor.add_argument("--verbose", action="store_true", help="show full paths to installed tools")
    doctor.add_argument("--auth", action="store_true",
                        help="also ask each configured provider's CLI whether it is signed in (no model call)")
    check_parser = commands.add_parser("check", help="run the build checks on the working tree: no model call, no task")
    check_parser.add_argument("--json", action="store_true", help=machine)
    check_parser.add_argument("--integrated", metavar="PIN",
                              help="in the feature clone: verify the entire pinned order, build and run the owner's check")
    check_parser.add_argument("--together", nargs="+", metavar="ID", default=[],
                              help="ask whether exactly these finished tasks, in the order they build on each other, are "
                                   "one complete delivery on the last commit. A task you leave out is not checked")
    check_parser.add_argument("--acceptance", metavar="FILE",
                              help="with --together: your own check of the whole, committed outside [workspace] before "
                                   "the first task. It gets the path of a fresh clone and answers with its exit code. "
                                   "Only this file is locked, not the files it imports")
    suggestions = commands.add_parser(
        "suggest", help="one model call that proposes small tasks backed by evidence in the code and its history")
    suggestions.add_argument("type", nargs="?", metavar="TYPE", help="only this kind: " + ", ".join(sorted(KINDS)))
    suggestions.add_argument("--path", metavar="FOLDER", help="only tasks inside this folder of the repository")
    suggestions.add_argument("--limit", type=int, choices=range(1, SUGGEST_MAX + 1),
                             help=f"maximum distinct choices (default {SUGGEST_DEFAULT}, JSON keeps all rows unless set)")
    suggestions.add_argument("--json", action="store_true", help=machine)
    suggestions.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
    suggestions.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
    commands.add_parser("list", help="all tasks, one line each").add_argument(
        "--json", action="store_true", help=machine)
    rename = commands.add_parser("rename", help="change a local feature title, keeping the branch and ID")
    rename.add_argument("feature_id", metavar="FEATURE_ID")
    rename.add_argument("title", metavar="NAME")
    status = commands.add_parser("status", help="where each task is and what to run next")
    status.add_argument("task", nargs="?")
    status.add_argument("--verbose", action="store_true", help=technical)
    status.add_argument("--json", action="store_true", help=machine)
    findings = commands.add_parser("findings", help="manage repository-local SARIF 2.1.0 findings")
    actions = findings.add_subparsers(dest="finding_action", required=True)
    scan = actions.add_parser("import", help="import a local SARIF report")
    scan.add_argument("file", type=Path)
    scan.add_argument("--confirm-rescan", action="store_true",
                      help="attest this scan ran on this repository at the recorded revision")
    actions.add_parser("list", help="list findings and verification status")
    for name, help_text in (("show", "show a finding"), ("plan", "preview its remediation task"),
                            ("fix", "register its remediation task for the normal approval workflow")):
        actions.add_parser(name, help=help_text).add_argument("finding", metavar="ID")
    commands.add_parser("backlog", help="the historical findings and the task list")
    commands.add_parser("config", help="show or change your personal settings").add_argument(
        "words", nargs=argparse.REMAINDER, metavar="SETTING VALUE",
        help="nothing to show them, or: diff-viewer terminal|intellij|vscode|manual|custom [command ...], "
             "workflow [auto|NAME], profile [flow|standard|strict|team], worktree on|off, lessons on|off, acceptance FILE|off, "
             "or sandbox [off] for supported offline builds")
    commands.add_parser("lessons", help="what earlier tasks taught this project, and how to leave it out. Reads only")
    models = commands.add_parser("models")
    models.add_argument("--pipeline")
    models.add_argument("--catalog", action="store_true", help="official non-inference catalog/auth probes")
    for name in ("new", "feature", "refactor", "intake"):
        sub = commands.add_parser(name)
        if name in ("new", "feature", "refactor"):
            sub.add_argument("words", nargs="*", metavar="DESCRIPTION",
                             help=("a quoted description or a title for --file. " +
                                   ("Optionally start with KIND from " + ", ".join(sorted(KINDS))
                                    if name == "new" else "A Markdown path also works. Large requests can use a private clone.")))
            sub.add_argument("--file", type=Path, dest="request_file", metavar="REQUEST.md",
                             help="use a UTF-8 Markdown or text request with the normal task options, including --auto")
            if name in ("feature", "refactor"):
                sub.description = (f"In an interactive terminal, {name} runs automatically after confirmation. "
                                   f"Team approvals still apply. For one task step by step, use {cli()} new {name}.")
                sub.add_argument("--name", dest="feature_name", metavar="TITLE",
                                 help="use a short title instead of the first request line")
                if name == "refactor":
                    sub.set_defaults(command="feature", kind="refactor", resume=None)
                    sub.epilog = "Continue a saved multi-part refactor with verrun feature --resume."
                else:
                    sub.add_argument("--kind", choices=("feature", "refactor"), help="task kind for all parts")
                    sub.add_argument("--resume", nargs="?", const=True, metavar="FEATURE_ID",
                                     help="continue by ID, slug or title. Omit when only one is unfinished")
                sub.add_argument("--plan", type=Path, metavar="PLAN.json",
                                 help="preview a multi-part JSON plan without a model call, or add --auto to execute it")
                sub.add_argument("--compose", action="store_true",
                                 help="ask for a plan even if the request looks small (terminal confirmation)")
                sub.add_argument("--draft-plan", type=Path, metavar="PLAN.json",
                                 help="draft a new plan offline from --file REQUEST.md (## per part, - per file)")
                sub.add_argument("--prepare", type=Path, metavar="DIRECTORY",
                                 help="register the plan in a new private clone outside this repository")
                sub.add_argument("--acceptance", metavar="FILE",
                                 help="committed owner check outside the workspace (required with --prepare)")
                sub.add_argument("--json", action="store_true", help=machine)
        else:
            sub.add_argument("file", type=Path)
            sub.add_argument("--kind", choices=sorted(KINDS), default="feature")
        sub.add_argument("--priority", choices=sorted(PRIORITIES))
        sub.add_argument("--depends-on", action="append", default=[], metavar="ID",
                         help="wait for this task to complete (ordering only, repeatable)")
        sub.add_argument("--requires-source", action="append", default=[], metavar="ID",
                         help="also require the verified changes from this task in the source (repeatable)")
        if name in ("new", "feature", "refactor"):
            sub.add_argument("--describe", action="store_true", help=DESCRIBE_HELP)
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            automatic_options(sub)
            sub.add_argument("--non-interactive", dest="interactive", action="store_false", default=None,
                             help="register only. With --auto, unattended builds require enforced OS isolation")
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
            sub.add_argument("--no-check", action="store_true", help=NO_CHECK_HELP)
            sub.add_argument("--check", action="store_true", help=CHECK_HELP)
    for name in ("show", "diff", "worktree", "commit", "refine", "plan", "review-plan", "approve", "run", "resume",
                 "run-all", "report", "reverify", "pause", "cancel", "close"):
        sub = commands.add_parser(name)
        if name == "run-all":
            sub.add_argument("--integrate", metavar="PIN",
                             help="with --isolated: run a prepared order in its private clone and fast-forward "
                                  "its batch branch after each verified part. --dry-run only inspects the order")
            sub.add_argument("--isolated", action="store_true",
                             help="allow automatic tasks in private, offline OS sandboxes, with local commits")
        if name != "run-all":
            sub.add_argument("task", nargs="?" if name == "report" else None)
        else:
            sub.add_argument("--priority", choices=sorted(PRIORITIES))
        pipeline_help = ("leave unset to let Verrun select the pipeline from the task risk. "
                         "Forcing Fast stops tasks that require a plan")
        sub.add_argument("--pipeline", help=pipeline_help if name in {"refine", "run-all"} else None)
        if name in {"show", "report", "approve", "run", "resume", "refine"}:
            sub.add_argument("--verbose", action="store_true", help=technical)
        if name in {"show", "diff", "report", "reverify", "run-all"}:
            sub.add_argument("--json", action="store_true", help=machine)
        if name == "reverify":
            sub.add_argument("--from-commit", required=True, metavar="SHA",
                             help="verify a local commit without changing the historical task")
        if name == "report":
            sub.add_argument("--last", type=int, metavar="N", help="with --stats, count the N most recently active tasks")
            report_mode = sub.add_mutually_exclusive_group()
            report_mode.add_argument("--stats", action="store_true",
                                     help="totals over every saved task, from the saved state only; takes no task ID")
            report_mode.add_argument("--debug", action="store_true",
                                     help="inspect saved checkpoint counts, stops and open IDs without writing a report")
            report_mode.add_argument("--compare-commit", metavar="SHA",
                                     help="compare a local commit with the task's saved candidate and GREEN evidence")
        if name == "show":
            sub.add_argument("--plan", action="store_true", help="show the current plan instead of the specification")
        if name == "diff":
            sub.add_argument("--side-by-side", action="store_true", help="two columns; needs delta")
            sub.add_argument("--stat", action="store_true", help="only the changed files and line counts")
            sub.add_argument("--open", action="store_true",
                             help=f"show the changes in your preferred diff viewer ({cli()} config)")
            sub.add_argument("--viewer", choices=sorted(VIEWERS), help="use this viewer for this one command")
        if name == "worktree":
            sub.add_argument("--open", action="store_true", help=f"open the worktree in your editor ({cli()} config)")
            sub.add_argument("--remove", action="store_true",
                             help="remove the worktree, unless it holds changes Verrun did not write")
        if name == "commit":
            sub.add_argument("--message", help="the first line of the commit message instead of the generated one")
        if name == "close":
            sub.add_argument("--delivered-by-hand", action="store_true",
                             help="record that you finished this task yourself; it ends as cancelled does")
            sub.add_argument("--commit", metavar="SHA", help="the commit you made by hand; it must be in this repository")
        if name in {"refine", "plan", "review-plan", "run", "resume", "run-all", "reverify"}:
            if name != "reverify":
                sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--subscription-only", action="store_true",
                             help="for this command only: attest that subscription usage is authorized and overages are off (setup saves it)")
            sub.add_argument("--authorize-claude", action="store_true",
                             help="for this command only: authorize this Claude account (setup saves it for the project)")
            sub.add_argument("--retry-agent", action="store_true", help="request a fresh result instead of a cached artifact")
        if name in {"run", "resume"}:
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--interactive", dest="interactive", action="store_true", default=None)
            group.add_argument("--non-interactive", dest="interactive", action="store_false")
            automatic_options(sub)
            sub.add_argument("--max-calls", type=int, metavar="N", help=MAX_CALLS_HELP)
        if name == "refine":
            sub.add_argument("--provider", choices=sorted(ADAPTERS))
            sub.add_argument("--answer", metavar="TEXT",
                             help="answer a pending clarification and refine again. Leave out secrets. "
                                  "Your shell may keep this text in its history")
            sub.add_argument("--no-check", action="store_true", help=NO_CHECK_HELP)
            sub.add_argument("--check", action="store_true", help=CHECK_HELP)
        if name in {"run", "resume"}:
            sub.add_argument("--provider", choices=sorted(ADAPTERS),
                             help="run the remaining model stages of this task on this signed-in provider; "
                                  "remembered for the task, and for claude it also authorizes Claude")
            sub.add_argument("--model", help="model for --provider instead of its default_model")
        if name == "resume":
            sub.add_argument("--test-feedback", metavar="TEXT",
                             help="with --retry-agent, give the stopped test writer a concrete observation to verify")
            sub.add_argument("--from-commit", metavar="SHA",
                             help="review a local commit on the approved baseline and verify it as a manual proposal")
            sub.add_argument("--recheck", action="store_true",
                             help="after failed build checks, build the same candidate again without a model call")
        if name == "approve":
            approval = sub.add_mutually_exclusive_group()
            approval.add_argument("--baseline", action="store_true")
            approval.add_argument("--lessons", action="store_true",
                                  help="review and confirm repository lessons from a completed task")
    # argparse 3.14 assigns its own colours to paths, placeholders and command names.
    for item in (parser, *commands.choices.values()):
        if hasattr(item, "color"):
            item.color = False
    return parser

DESCRIBE_HELP = ("answer a few questions first, review and change the answers, and register the result. "
                 "Needs a terminal. Cancelling registers nothing")

CHECK_HELP = "run the project's checks before the first model call, and stop without a model call when they fail"

NO_CHECK_HELP = ("do not run the project's checks before the first model call; remembered for the task. "
                 "Use it to work on a failing build itself")
