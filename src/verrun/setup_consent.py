"""The two permissions setup asks for: who needs which, what a missing one blocks, and what each answer does.

Rules and words only. Nothing here asks a question, reads a file or writes one. Setup keeps three things apart: a
sign-in belongs to the provider's own CLI, a permission is the owner's yes to one question, and saving writes both
permissions and roles to the personal settings.

y gives the one permission its question names. Enter gives nothing. A saved permission is taken back, and a setup
that still lacks one is saved, only when the owner names that choice.
"""
from .providers import NAMES

SUBSCRIPTION, CLAUDE = "subscription_confirmed", "claude_authorized"
# Each permission: the question that gives it and what taking it back means.
CONSENTS = {
    SUBSCRIPTION: (
        "Use your existing subscriptions for this project, with paid overages, purchased credits, paid extra usage and additional API spending disabled?",
        "Take back the confirmation that your subscriptions may be used for this project?"),
    CLAUDE: (
        "Allow Verrun to use your Claude subscription for this project until you revoke permission?",
        "Revoke Verrun's permission to use your Claude subscription for this project?"),
}
WORDS = {SUBSCRIPTION: "subscription", CLAUDE: "Claude"}
ENTER = {SUBSCRIPTION: "no cloud calls", CLAUDE: "no Claude calls"}


def joined(names):
    names = list(names)
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def words(consents):
    return joined(WORDS[name] for name in consents)


def needed(providers):
    """Every cloud provider needs the subscription permission, and Claude its own as well. A local model needs none."""
    return [SUBSCRIPTION] * (set(providers) != {"local"}) + [CLAUDE] * ("claude" in providers)


def missing(settings, providers):
    return [name for name in needed(providers) if not settings.get(name)]


def saved_permissions(settings, providers):
    """Summarize only the permissions used by the saved providers."""
    values = [f"{WORDS[name]} {'yes' if settings.get(name) else 'no'}" for name in needed(providers)]
    return " · ".join(["Saved permissions", *values]) if values else ""


def blocked(lacks, providers):
    """Whose calls stay blocked. Without the subscription permission that is every cloud provider."""
    names = [name for name in providers if name != "local"] if SUBSCRIPTION in lacks else ["claude"]
    return (f"{joined(NAMES.get(name, name) for name in names)} calls through Verrun will stay blocked until you give "
            f"{words(lacks)} permission.")


def introduction(settings, providers, *, review, switching=False):
    """What is missing and what is already saved, before the first question. Empty where no permission plays a part.

    review: the owner confirms the whole setup at the end. Without it, the last permission given is saved at once.
    switching: the owner is choosing a provider. Taking a permission back is then not offered, only pointed to.
    """
    lacks, needs = missing(settings, providers), needed(providers)
    kept = [name for name in needs if settings.get(name)]
    unused = [name for name in CONSENTS if settings.get(name) and name not in needs]
    lines = []
    if lacks:
        if len(lacks) > 1:
            lines.append("Claude needs both permissions. The first applies to all cloud providers.")
        else:
            lines.append(f"These roles need {words(lacks)} permission."
                         + (f" Your {words(kept)} permission is saved and stays." if kept else ""))
        lines.append("If you agree, type y or yes at each permission question. Enter means no.")
        lines.append("Nothing is saved before you confirm it at the end." if review else
                     "A finished setup is saved right away.")
    elif kept:
        lines.append("Every permission these roles need is saved.")
    if unused:
        lines.append(f"Saved, but not used by these roles: {words(unused)} permission."
                     + (f" Run setup without --provider to take {'it' if len(unused) == 1 else 'them'} back."
                        if switching else ""))
    if SUBSCRIPTION in lacks:
        lines.append("Verify in each account that paid overages, purchased credits and extra usage are off.")
    return lines


def unfinished_choices(lacks):
    """Saving a setup that lacks a permission is a choice of its own, so that no y can mean it by accident."""
    return [("back", f"Ask me again about {words(lacks)} permission"),
            ("save", "Save it unfinished. Those calls stay blocked"),
            ("stop", "Write nothing and end setup")]


def take_back_choices(settings):
    """(name, what it does, the permissions it takes back) for what is saved. Nothing saved is nothing to choose."""
    rows = [(WORDS[name].lower(), CONSENTS[name][1].rstrip("?"), [name]) for name in CONSENTS if settings.get(name)]
    if len(rows) > 1:
        rows.append(("both", "Take back both permissions", list(CONSENTS)))
    return [("keep", "Change nothing", []), *rows] if rows else []


def guidance(settings, providers):
    """How to go on from what was saved. Setup asks only for what is missing, so nothing saved is at risk."""
    lacks = missing(settings, providers)
    kept = [name for name in needed(providers) if name not in lacks]
    lines = []
    if SUBSCRIPTION in lacks:
        lines.append("Run setup again and answer y to the subscription question, or add --subscription-only "
                     "to each live command.")
        if CLAUDE in lacks:
            lines.append("Claude also needs a separate yes. The subscription flag alone cannot authorize it.")
    elif lacks:
        lines.append("Run setup again and answer y to the Claude question.")
    if lacks and kept:
        lines.append(f"Your {words(kept)} permission is saved. Setup does not ask for it again.")
    return lines
