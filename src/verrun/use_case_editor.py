"""Ask for, show and change one use case at a terminal. Nothing is saved, registered or sent to a model here."""
from dataclasses import replace

from . import progress, ui, use_case
from .use_case import CONFIRMED, OPEN, SUGGESTED

RETRIES = 3
MARKS = {CONFIRMED: ("ok", "confirmed"), SUGGESTED: ("warn", "suggested"), OPEN: ("muted", "open")}
GAP = " " * 6


def ask_line(ask, out, prompt):
    """One line of plain text, or None after too many lines that cannot be kept."""
    for _ in range(RETRIES):
        text = " ".join(ask(ui.prompt_text(prompt) + " ").split())
        if not (reason := use_case.typed_problem(text)):
            return text
        out(ui.badge("warn", reason))
    return None


def ask_answer(case, index, ask, out):
    """The case after one question. Enter changes nothing."""
    question, current = use_case.questions(case.kind)[index], case.answers[index]
    out("")
    out(ui.heading(question.label))
    out(ui.wrap(question.ask, indent="  "))
    for line in use_case.shown_lines(question, current):
        out(ui.wrap(f"{current.state.capitalize()}: {line}", indent="  ", subsequent_indent="    "))
    if current.state == SUGGESTED:
        out("  y accepts it, your own text replaces it, - removes it, Enter leaves it unconfirmed.")
    elif current.lines:
        out("  Your own text replaces it, - removes it, Enter keeps it.")
    first = ask_line(ask, out, "  › " + ("AC1:" if question.several else ""))
    if not first:
        return case
    if first == "-":
        return use_case.with_answer(case, index, ())
    if current.state == SUGGESTED and first.casefold() in {"y", "yes"}:
        return use_case.confirmed(case, index)
    lines = [first]
    while question.several and (more := ask_line(ask, out, f"  › AC{len(lines) + 1} (Enter when done):")):
        lines.append(more)
    return use_case.with_answer(case, index, lines)


def change_request(case, ask, out):
    out("")
    out(ui.heading("Request"))
    out(ui.wrap(case.request, indent="  "))
    text = ask_line(ask, out, "  › New text (Enter keeps it):")
    return replace(case, request=text) if text else case


def preview(case):
    lines = [ui.heading(f"Your {case.kind}"), "", ui.wrap(f"1. Request: {case.request}", " " * 5, indent="  ")]
    for number, (question, answer) in enumerate(zip(use_case.questions(case.kind), case.answers, strict=True), 2):
        level, word = MARKS[answer.state]
        lines += ["", f"  {number}. {ui.heading(question.label)}  {ui.status(word, level=level)}"]
        lines += [ui.wrap(line, GAP + "  ", indent=GAP) for line in use_case.shown_lines(question, answer)]
    if case.evidence:
        lines += ["", "  Found in the source", *(ui.wrap(entry, GAP + "  ", indent=GAP) for entry in case.evidence)]
    if case.conditions:
        lines += ["", "  Conditions in the suggestion",
                  *(ui.wrap(entry, GAP + "  ", indent=GAP) for entry in case.conditions)]
    if any(answer.state == OPEN for answer in case.answers):
        lines += ["", ui.wrap("Open questions are passed on as open. Refinement records its assumptions, and you see "
                              "them before you approve the scope.", indent="  ")]
    return "\n".join(lines)


def difference(before, after):
    """The fields that differ, old lines before new ones."""
    rows = [("Request", (before.request,), (after.request,))] if before.request != after.request else []
    for question, old, new in zip(use_case.questions(before.kind), before.answers, after.answers, strict=True):
        if old != new:
            rows.append((question.label, *([f"{line} ({answer.state})" for line in use_case.shown_lines(question, answer)]
                                           for answer in (old, new))))
    lines = []
    for label, old, new in rows:
        lines += ["", ui.heading(f"Changed: {label}"),
                  *(ui.style(ui.wrap(f"- {line}", "    ", indent="  "), progress.BOLD_RED) for line in old),
                  *(ui.style(ui.wrap(f"+ {line}", "    ", indent="  "), progress.GREEN_BOLD) for line in new or ["(open)"])]
    return "\n".join(lines)


def describe(start, ask, out=print):
    """The text to register, or None when the owner cancels."""
    case = start
    fields = len(case.answers) + 1
    out(ui.panel("\n".join([ui.heading("Describe the task"), "", ui.wrap(case.request, indent="  "), "",
                            f"  {fields - 1} short questions. Press Enter to leave one open.",
                            "  Nothing is registered and no model is called while you answer."]), rules_only=True))
    for index in range(len(case.answers)):
        case = ask_answer(case, index, ask, out)
    refused = 0
    show = True
    while refused < RETRIES:
        if show:
            out("")
            out(ui.panel(preview(case), rules_only=True))
        show = False
        reply = ask(ui.prompt_text(f"› Use this? y = yes, 1-{fields} = change, t = show the full text, q = cancel:")
                    + " ").strip().casefold()
        text = use_case.request_text(case, start)
        if reply in {"y", "yes"}:
            if not (reason := use_case.problem(text)):
                return text
            out(ui.badge("warn", reason))
        elif reply in {"q", "n", "no"}:
            return None
        elif reply == "t":
            out("\n" + text + "\n")
            refused = 0
            continue
        elif reply.isascii() and reply.isdigit() and 1 <= int(reply) <= fields:
            changed = (change_request(case, ask, out) if int(reply) == 1
                       else ask_answer(case, int(reply) - 2, ask, out))
            out(difference(case, changed) or "  No change.")
            case, refused, show = changed, 0, True
            continue
        else:
            out(ui.badge("warn", f"Answer y, a number from 1 to {fields}, t or q."))
        refused += 1
    return None
