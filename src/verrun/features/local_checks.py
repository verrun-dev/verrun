"""Combine plan confirmation with a single local build permit for the first pending part."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .. import progress, readiness
from ..build_execution import BuildPermit, setup_digest
from ..cli_commands import automatic_run
from ..core import Blocked, load_config, require, safe_path
from . import private


@dataclass
class PartChecks:
    """One terminal decision in memory. Later parts must obtain their own permission."""
    root: Path
    pin: str
    settings: str
    first: str | None
    interrupted: bool = False
    limit: int | None = None

    def bind(self, batch, key, auto):
        require((batch.root, batch.pin) == (self.root, self.pin) and
                private.settings(batch.cfg) == self.settings and
                private.settings(load_config(safe_path(batch.root, ".verrun/verrun.toml"))) == self.settings,
                "The part, order or settings changed after confirmation. Review the plan again.")
        if self.first is None:
            return  # Ordinary terminal question for each subsequent part.
        require(key == self.first, "The first pending part changed. Review the plan again.")
        self.first = None
        if self.limit is not None:
            auto.lower_limit(self.limit)
        auto.consent_setup = readiness.setup_digest(batch.cfg)
        auto.permit = BuildPermit(self.root, key, setup_digest(batch.cfg), uuid4().hex)
        progress.say(f"[VERRUN] {key} · local checks authorized in this plan confirmation")


def confirm(ask, batch, pending, limit, question, proof):
    """A yes covers one part. Later parts may run code that does not exist yet."""
    cfg = batch.cfg
    settings = private.settings(cfg)
    first = pending[0]
    used = len(list(safe_path(batch.local, first).glob("*/result.json")))
    lines = [
        f"Allow build checks in {batch.root} for this command only?",
        f"  {first} · .verrun/verrun.toml · Minimum proof: {proof}, {automatic_run.check_names(cfg['quality'])}",
        "  Project commands run outside the OS sandbox with your account's permissions.",
        "  This includes generated code, source, candidate, derived files and repeat checks.",
        "  Each part can create a local commit. Risk checks and owner approvals still apply.",
        f"  y = confirm the plan, final checks and {first} only ({used} of {limit} calls used).",
    ]
    if hint := automatic_run.lower_limit_hint(first, used, limit):
        lines.append(hint)
    if len(pending) > 1:
        lines.append(f"  Verrun will ask again before {pending[1]} runs local checks. "
                     "Each later part asks separately because it can run newly generated code.")
    text = question + "\n" + "\n".join(progress.printable(line) for line in lines)
    try:
        approved, total = automatic_run.confirm_build(
            ask, text + "\n[y/N] (Enter = save plan and stop) ", used=used, limit=limit)
    except KeyboardInterrupt:
        return PartChecks(batch.root, batch.pin, settings, None, interrupted=True)
    except (Blocked, EOFError):
        approved, total = False, None
    return PartChecks(batch.root, batch.pin, settings, first if approved else None, limit=total)
