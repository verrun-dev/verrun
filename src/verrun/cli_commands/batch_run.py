"""Dispatch a queue or a pinned feature through the same single-task command as the terminal."""
from collections.abc import Callable
from dataclasses import dataclass

from .. import progress
from ..core import Blocked, INTERRUPTED, VerrunError, require, safe_path
from . import batch_decisions, batch_queue


@dataclass(frozen=True)
class BatchRunner:
    """Bind the CLI dependencies once per invocation. Each isolated task gets a fresh executor and run."""

    command: Callable
    automatic: Callable
    executor: Callable
    available: Callable[[bool], bool]
    state: Callable
    emit: Callable
    stopped: int

    def _isolated_part(self, root, cfg, key, typed, flags, part=None, checkpoint=None):
        from ..verification import isolated_java
        tools = isolated_java.plan(root, cfg["quality"])
        executor = self.executor()
        try:
            if tools:
                executor.provision(tools)
            auto = self.automatic(typed, executor=executor)
            if part is not None:
                auto.batch_part = part
            if checkpoint:
                auto.feature_checkpoint = checkpoint
            return self.command(["resume", key, "--auto", "--non-interactive", *flags], root, carried=auto)
        finally:
            executor.cleanup()

    def _integrate(self, root, cfg, local, args, typed, flags):
        from .batch_integrate import Integration
        require(args.isolated and not args.priority and not args.pipeline,
                "A pinned feature requires --isolated and runs without a priority or pipeline override")
        batch = Integration(root, local, cfg, args.integrate)
        if args.dry_run:
            preview = batch.preview()
            if args.json:
                self.emit(preview)
            else:
                print(f"Private branch · {preview['branch']} · {len(preview['applied'])} integrated")
                for key in preview["remaining"]:
                    print(f"  {key} · {preview['stages'][key]}")
                print("Preview only. The final build and acceptance check are a separate command.")
            return 0

        checkpoint = getattr(getattr(args, "automatic_run", None), "feature_checkpoint", None)
        return self._parts(batch, typed, flags, checkpoint, attended=False)

    def attended_parts(self, batch, typed, flags, checkpoint, *, checks=None):
        """Only a confirmed feature in a terminal. Never a run-all option or a sandbox retry."""
        require(batch.plan["version"] == 2, "Attended checks require a managed feature")
        return self._parts(batch, typed, flags, checkpoint, attended=True, checks=checks)

    def _parts(self, batch, typed, flags, checkpoint, *, attended, checks=None):
        root, local, cfg = batch.root, batch.local, batch.cfg

        def dispatch(part):
            nonlocal checkpoint
            key = part["id"]
            state = self.state(safe_path(local, key), cfg["tasks"][key])
            stage = state.data["stage"]
            point, checkpoint = checkpoint, None
            if point:
                require(batch.plan["version"] == 2 and point.pin == batch.pin and point.matches(root, state),
                        "The interrupted part changed after confirmation. Review the feature again.")
            elif stage in INTERRUPTED:
                progress.say(f"[VERRUN] Batch stopped at {key}. Review the {stage} task before continuing.")
                return self.stopped
            if not attended and not self.available(True):
                progress.say("[VERRUN] Integration requires an available OS sandbox.")
                return self.stopped
            if batch.plan["version"] == 2:
                number = batch.parts.index(part) + 1
                progress.say(f"[VERRUN] Part {number}/{len(batch.parts)} · {key}")
            else:
                progress.say(f"[VERRUN] Batch · {key}")
            if attended:
                from ..features.confirmation import minimum_proof
                # Each part still gets a distinct, setup-bound permit and budget.
                auto = self.automatic(typed, person=True, feature_resume=typed, minimum_proof=minimum_proof(cfg, part))
                auto.batch_part = part
                if checks is not None:
                    checks.bind(batch, key, auto)
                if point:
                    auto.feature_checkpoint = point
                return self.command(["resume", key, "--auto", *flags], root, typed=typed, carried=auto)
            if point:
                return self._isolated_part(root, cfg, key, typed, flags, part, point)
            return self._isolated_part(root, cfg, key, typed, flags, part)

        return batch.run(dispatch)

    def run_all(self, root, cfg, local, args, typed):
        """Run eligible tasks in priority order, stopping at the first incomplete task."""
        json_mode = bool(getattr(args, "json", False))
        dry_run = bool(getattr(args, "dry_run", False))
        require(not json_mode or dry_run, "run-all --json requires --dry-run")
        pipeline = getattr(args, "pipeline", None)
        if pipeline and "pipelines" in cfg and pipeline not in cfg["pipelines"]:
            raise Blocked(f"Unknown pipeline: {pipeline}")
        priority = getattr(args, "priority", None)
        isolated = bool(getattr(args, "isolated", False))
        flags = ["--" + opt for opt in ("subscription-only", "authorize-claude", "retry-agent")
                 if getattr(args, opt.replace("-", "_"), False)]
        if pipeline:
            flags += ["--pipeline", pipeline]
        if getattr(args, "integrate", None) is not None:
            return self._integrate(root, cfg, local, args, typed, flags)
        tasks = cfg["tasks"]

        def inspect():
            return batch_queue.inspect_queue(
                root,
                cfg,
                local,
                tasks=tasks,
                priority=priority,
                pipeline=pipeline,
                isolated=isolated,
                args=args,
                state_reader=lambda item: self.state(safe_path(local, item["id"]), item),
                unattended_available=bool(self.available(isolated)),
            )

        if dry_run and json_mode:
            self.emit(inspect())
            return 0
        stages = {key: self.state(safe_path(local, task["id"]), task).data["stage"]
                  for key, task in tasks.items()}
        pending, completed = batch_queue.select_pending(tasks, stages, priority=priority)
        if dry_run:
            if isolated and pending:
                from ..verification import isolated_java
                try:
                    tools = isolated_java.plan(root, cfg["quality"])
                except VerrunError as error:
                    progress.say(f"[VERRUN] {error}")
                else:
                    if tools:
                        progress.say(f"[VERRUN] {isolated_java.PREVIEW}")
            for line in batch_queue.preview_lines(pending, stages, completed, inspect):
                progress.say(line)
            return 0
        available = bool(pending) and self.available(isolated)
        while True:
            step = batch_decisions.next_step(pending, completed, isolated=isolated, unattended_available=available)
            if step.action == "empty":
                return 0
            require(step.entry is not None, "Batch has unmet dependencies")
            key, task = step.entry
            if step.action == "isolation_required":
                progress.say(f"[VERRUN] Batch stopped at {key}. Unattended candidate checks require enforced "
                             "OS isolation. Use run-all --isolated with an available OS sandbox or run tasks interactively.")
                return self.stopped
            pending.remove(step.entry)
            progress.say(f"[VERRUN] Batch · {key}")
            if step.action == "run":
                result = self.command(["run", key, "--non-interactive", *flags], root)
            else:
                # A batch may refine a new task, but cannot unpause an interrupted one or answer an owner prompt.
                stage = self.state(safe_path(local, task["id"]), task).data["stage"]
                if step.after_stage(stage).action != "resume":
                    progress.say(f"[VERRUN] Batch stopped at {key}. Review the interrupted task before resuming.")
                    return self.stopped
                result = self._isolated_part(root, cfg, key, typed, flags)
            if result or self.state(safe_path(local, task["id"]), task).data["stage"] != "COMPLETED":
                progress.say(f"[VERRUN] Batch stopped at {key}")
                return result or 1
            completed.add(key)
