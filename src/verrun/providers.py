import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryFile
from threading import Event, Lock
import time

from .cli import cli
from .provider_adapters import ProcessFailure, structured, tool_activity
from .provider_adapters.claude import ClaudeCli
from .provider_adapters.codex import CodexCli
from .provider_adapters.gemini import AntigravityCli
from .provider_adapters.local import LocalHttpProvider
from .provider_contract import (AgentResult, ProcessResult, CATALOG, CREDENTIAL_VALUE, redact, requested_effort,
                                valid_local)
from .kernel import Blocked, VerrunError, require
from . import progress as ticker


# Keep only operating-system and build variables. The official clients find their own
# standard subscription stores; do not pass alternate homes, gateways, proxies, or ADC.
INHERIT = {"HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
           "TMPDIR", "TZ", "JAVA_HOME", "SYSTEMROOT", "__CF_USER_TEXT_ENCODING"}
# A browser sign-in also needs the desktop session, to open the browser on Linux and to draw the terminal.
SIGN_IN_INHERIT = {"DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "BROWSER",
                   "COLORTERM"}
CREDENTIAL_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|BASE_URL|VERTEX|BEDROCK|FOUNDRY|PROXY",
                              re.IGNORECASE)


def environment(source=None):
    source = os.environ if source is None else source
    return {k: v for k, v in source.items() if k in INHERIT}


def sign_in_environment(source=None):
    """The environment for an official sign-in: the same allowlist as a model call, and the desktop session."""
    source = os.environ if source is None else source
    return {**environment(source), **{k: v for k, v in source.items() if k in SIGN_IN_INHERIT}}


def credential_names(source=None):
    source = os.environ if source is None else source
    return sorted(k for k in source if k not in INHERIT and CREDENTIAL_NAMES.search(k))


def failure_kind(message):
    rules = {
        "model_unavailable": r"unknown model|invalid model|model not found|model.{0,60}(not supported|unavailable|no access)|"
                             r"do not have access to (this|the) model",
        "quota": r"rate.limit|quota|usage.limit|insufficient.credit|billing|overage|extra usage|run out of|limit reached|hit your limit",
        "authentication": r"authenti(?:cation required|cation failed|cate)|unauthorized|invalid api key|not logged in|"
                          r"please log in|sign in required|http 401",
        "permission": r"permission denied|operation not permitted|sandbox.*not available|requires approval",
    }
    return next((kind for kind, rx in rules.items() if re.search(rx, message, re.I)), "process_error")


# What a sign-in check found. A model catalog shows that agy can reach the account, not every term of the plan.
SIGNED_IN = "signed in"
SIGN_IN_REQUIRED, INVALID_MODE, UNVERIFIED = "sign-in required", "invalid sign-in mode", "could not verify"
NETWORK = re.compile(r"network|connection|timed? ?out|dns|unreachable|offline|getaddrinfo|ENOTFOUND|ECONN", re.I)
NAMES = {"codex": "Codex", "claude": "Claude", "gemini": "Gemini", "local": "Local model"}


class SignInRequired(Blocked):
    """The provider's CLI is not signed in. Only ./verrun setup offers its official sign-in."""

    def __init__(self, provider):
        super().__init__(f"{NAMES.get(provider, provider)} sign-in required. Run {cli()} setup to sign in. "
                         "No model call was started.")
        self.provider = provider


def unverified(result):
    """A status command that neither confirmed nor refused the sign-in: never read as an expired login."""
    return UNVERIFIED, "network error" if NETWORK.search(result.stdout + result.stderr) else "unexpected answer"


def sign_in_status(name, executable, cwd):
    """The sign-in state of one CLI from its own status or catalog command. No inference, no credential file."""
    try:
        return ADAPTERS[name].sign_in(executable, cwd)
    except ProcessFailure as error:
        return UNVERIFIED, "timed out" if error.kind == "timeout" else error.kind
    except Blocked:
        return UNVERIFIED, "could not start the CLI"


def require_signed_in(name, state, detail, invalid):
    if state == SIGN_IN_REQUIRED:
        raise SignInRequired(name)
    require(state != INVALID_MODE, invalid)
    require(state in {SIGNED_IN, CATALOG}, f"Could not verify the {NAMES[name]} sign-in ({detail}). "
                                           "No model call was started; try again.")


GROUP_EXIT_GRACE = 2  # seconds to observe an exiting process group after permission was denied


def signal_group(child, sig):
    """Return False only when the group has gone. Never repeat a denied signal.

    macOS can deny a signal while the last member is exiting. A later response might
    be from a different group with the same ID, so after denial only probe for absence.
    """
    try:
        os.killpg(child.pid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        deadline = time.monotonic() + GROUP_EXIT_GRACE
        while time.monotonic() < deadline:
            child.poll()  # collect the leader if it has exited
            time.sleep(0.005)
            try:
                os.killpg(child.pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                continue
            break  # the number is in use, but we cannot safely signal it
        raise
    return True


def stop_group(child):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not signal_group(child, sig):
            return
        try:
            child.communicate(timeout=2)
            if sig == signal.SIGTERM:
                # Also remove any descendants that ignored TERM and detached their pipes.
                signal_group(child, signal.SIGKILL)
            return
        except subprocess.TimeoutExpired:
            pass


def run_streaming(argv, cwd, label, timeout, heartbeat, input_text, env, cancel):
    started = time.monotonic()
    with TemporaryFile() as source, TemporaryFile() as stdout, TemporaryFile() as stderr:
        source.write((input_text or "").encode())
        source.seek(0)
        try:
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=source, stdout=stdout, stderr=stderr,
                                     start_new_session=True)
        except OSError as error:
            raise Blocked(f"{label}: could not start executable ({error.strerror})") from error
        offset, pending, last = 0, b"", started
        with ticker.track(label, events=True) as shown:
            try:
                while True:
                    current = time.monotonic()
                    new = os.pread(stdout.fileno(), 262144, offset)
                    offset += len(new)
                    lines = (pending + new).split(b"\n")
                    pending = lines.pop()
                    if len(pending) > 1_000_000:
                        pending = b""
                    for line in lines:
                        activity = tool_activity(line)
                        if activity and re.fullmatch(r"[\w .,:-]{1,120}", activity):
                            shown.event(int(current-started), activity)
                            last = current
                    if child.poll() is not None:
                        stdout.seek(0)
                        stderr.seek(0)
                        return ProcessResult(argv, child.returncode, round(current-started, 3),
                                             stdout.read().decode(errors="replace"),
                                             stderr.read().decode(errors="replace"))
                    if cancel is not None and cancel.is_set():
                        raise ProcessFailure("cancelled", label)
                    if current - started >= timeout:
                        raise ProcessFailure("timeout", label)
                    if current - last >= heartbeat:
                        seconds = int(current-started)
                        shown.note(f"Alive · {seconds}s", f"[{label}] Alive · {seconds}s (no new tool event)")
                        last = current
                    time.sleep(0.25)
            except BaseException as failure:
                try:
                    stop_group(child)
                except PermissionError as error:
                    if isinstance(failure, (KeyboardInterrupt, SystemExit)):
                        raise failure from error
                    # No known provider outcome. recorded_call must keep this interruption.
                    raise ProcessFailure("cancelled", f"{label}: cannot terminate the model process group") from error
                raise


def run_process(argv, cwd, *, label, timeout, heartbeat=15, input_text=None, env=None, cancel=None,
                progress=True, quiescent=False, pass_fds=()):
    started = time.monotonic()
    if cancel is not None and cancel.is_set():
        raise ProcessFailure("cancelled", label)
    try:
        child = subprocess.Popen(argv, cwd=cwd, env=environment() if env is None else env,
                                 pass_fds=pass_fds, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                 errors="replace", start_new_session=True)
    except OSError as error:
        raise Blocked(f"{label}: could not start executable ({error.strerror})") from error
    with ticker.track(label, enabled=progress) as shown:
        may_signal = True
        try:
            last_progress = started
            pending = input_text
            while True:
                elapsed = time.monotonic() - started
                if cancel is not None and cancel.is_set():
                    raise ProcessFailure("cancelled", label)
                if elapsed >= timeout:
                    raise ProcessFailure("timeout", label)
                try:
                    stdout, stderr = child.communicate(input=pending, timeout=min(1, timeout - elapsed))
                    if quiescent:
                        # communicate reaped the leader. A remaining group member is a
                        # background process and can modify evidence after the check.
                        may_signal = False  # the group ID is unsafe until the probe succeeds
                        try:
                            may_signal = signal_group(child, 0)
                        except PermissionError as error:
                            raise Blocked(f"{label}: cannot inspect the check process group") from error
                        if may_signal:
                            raise Blocked(f"{label}: background processes remained after the check")
                    return ProcessResult(argv, child.returncode, round(time.monotonic() - started, 3), stdout, stderr)
                except subprocess.TimeoutExpired:
                    pending = None
                    current = time.monotonic()
                    if progress and current - last_progress >= heartbeat:
                        seconds = int(current - started)
                        shown.note(f"Working · {seconds} s", f"[{label}] Working · {seconds} s")
                        last_progress = current
        except BaseException as failure:
            if not may_signal:
                raise
            try:
                stop_group(child)
            except PermissionError as cleanup_error:
                raise Blocked(f"{failure}; {label}: cannot terminate the check process group") from cleanup_error
            raise


def metadata(argv, cwd):
    return run_process(argv, cwd, label=Path(argv[0]).name, timeout=25, progress=False)


# What a saved answer is bound to. The engine adds these fields from the call it made; no model is asked for them.
BINDING_FIELDS = ("task_id", "stage", "baseline_commit", "source_fingerprint", "plan_hash", "diff_hash")

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "report": {"type": "string"},
        "verdict": {"type": "string", "enum": ["DELIVERED", "APPROVED", "CHANGES_REQUIRED", "BLOCKED", "UNVERIFIED"]},
        "changes": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                     "properties": {k: {"type": "string"} for k in ("path", "before", "after")},
                     "required": ["path", "before", "after"]}},
    },
}
SCHEMA["required"] = list(SCHEMA["properties"])


class CodexProvider(CodexCli):
    login = ["-c", 'cli_auth_credentials_store="auto"', "login"]  # the official browser sign-in with ChatGPT

    def sign_in(self, executable, cwd):
        result = metadata([executable, *self.login, "status"], cwd)
        text = (result.stdout + result.stderr).lower()
        if result.code == 0 and "logged in using chatgpt" in text:
            return SIGNED_IN, "ChatGPT"
        if "not logged in" in text:
            return SIGN_IN_REQUIRED, "not signed in"
        return (INVALID_MODE, "not ChatGPT") if result.code == 0 and "logged in" in text else unverified(result)

    def check(self, executable, cwd, model):
        require_signed_in("codex", *self.sign_in(executable, cwd), "Codex requires the ChatGPT login mode")
        catalog = self.catalog(executable, cwd)
        require(model["model"] in catalog, f"Codex model unavailable in catalog: {model['model']}")
        require(effort_of(model, self) in catalog[model["model"]], "Codex reasoning effort is unsupported")
        return "ChatGPT mode; model and effort in bundled catalog"

    def catalog(self, executable, cwd):
        result = metadata([executable, "debug", "models", "--bundled"], cwd)
        require(result.code == 0, "Could not read Codex bundled model catalog")
        return {item["slug"]: [level["effort"] for level in item.get("supported_reasoning_levels", [])]
                for item in json.loads(result.stdout)["models"]}


class ClaudeProvider(ClaudeCli):
    login = ["auth", "login", "--claudeai"]  # the official browser sign-in with a Claude subscription
    plans = {"pro", "max", "max_5x", "max_20x", "ultra", "team", "enterprise"}

    def sign_in(self, executable, cwd):
        result = metadata([executable, "--restricted", "auth", "status", "--json"], cwd)
        auth = structured(result.stdout) or {}
        if auth.get("loggedIn") is False:  # only an explicit false means signed out; anything unclear is unverified
            return SIGN_IN_REQUIRED, "not signed in"
        if auth.get("loggedIn") is not True or result.code:
            return unverified(result)
        if (auth.get("authMethod") == "claude.ai" and auth.get("apiProvider") == "firstParty"
                and auth.get("subscriptionType") in self.plans):
            return SIGNED_IN, f"subscription {auth['subscriptionType']}"
        return INVALID_MODE, "not a first-party Claude subscription"

    def check(self, executable, cwd, model):
        state, detail = self.sign_in(executable, cwd)
        require_signed_in("claude", state, detail, "Claude requires a first-party Claude subscription login; "
                                                   "API, gateway and unknown modes are blocked")
        require(model["model"].startswith("claude-"), "Use a pinned Claude model identifier")
        return f"Claude {detail} mode; entitlement checked at invocation"


class AntigravityProvider(AntigravityCli):
    login = None  # agy has no sign-in subcommand: running `agy` itself offers the Google sign-in

    def sign_in(self, executable, cwd):
        return self.read_sign_in(self.models(executable, cwd))

    def read_sign_in(self, result):
        if result.code == 0:  # a catalog that names no model confirms nothing
            return (CATALOG, "Google account") if self.parse_catalog(result) else (UNVERIFIED, "no models listed")
        kind = failure_kind(result.stderr)
        return (SIGN_IN_REQUIRED, "not signed in") if kind == "authentication" else unverified(result)

    def check(self, executable, cwd, model):
        result = self.models(executable, cwd)
        require_signed_in("gemini", *self.read_sign_in(result), "Antigravity sign-in mode is not supported")
        require(model["model"] in self.parse_catalog(result),
                f"Antigravity model unavailable in account catalog: {model['model']}")
        return "Google sign-in model catalog; per-run settings disable API mode and Google AI credits"

    def models(self, executable, cwd):
        # Pin the same subscription settings for the read-only catalog check.
        return metadata([executable, "--settings", json.dumps(self.settings), "models"], cwd)

    def catalog(self, executable, cwd):
        result = self.models(executable, cwd)
        require(result.code == 0, f"Antigravity model catalog unavailable ({failure_kind(result.stderr)})")
        return self.parse_catalog(result)

    @staticmethod
    def parse_catalog(result):
        return {m.group(1) for line in result.stdout.splitlines()
                if (m := re.match(r"^\s*([a-z][a-z0-9.-]*-[a-z0-9.-]+)\s+", line))}


ADAPTERS = {"codex": CodexProvider(), "claude": ClaudeProvider(), "gemini": AntigravityProvider(),
            "local": LocalHttpProvider()}


def effort_of(profile, adapter=None):
    """The effort a call with this role profile is sent with: the role's own, else the one its provider's
    adapter falls back to. None where the provider is sent none and the model name carries the level.
    Everything that shows an effort to the owner asks here, so the screen says what the command line sends."""
    adapter = adapter or ADAPTERS.get(profile.get("provider"))
    return requested_effort(profile, adapter)


def executable_for(provider):
    executable = shutil.which(provider["executable"])
    require(executable is not None, f"Executable not found: {provider['executable']}")
    return executable


SUBSCRIPTION_MISSING = ("Verrun setup required: this project has no saved confirmation that your subscriptions may be "
                        f"used with paid overages and additional API spending disabled. Run {cli()} setup, or add "
                        "--subscription-only to this one command.")
CLAUDE_MISSING = ("Verrun setup required: Claude is configured for this task, but this project has no saved "
                  f"authorization to use your Claude subscription. Run {cli()} setup, or add --authorize-claude "
                  "to this one command.")


class Providers:
    """The provider sessions for one command. subscription and claude: the consents this command has, from its
    flags or from ./verrun setup. A signed-in CLI alone is never taken as either."""

    REUSE = 60  # seconds a passed check serves this command again: two reviews in parallel, not a cache

    def __init__(self, cfg, *, subscription=False, claude=False, local_transport=None):
        self.cfg = cfg
        self.cloud_consent = subscription
        self.local = LocalHttpProvider(local_transport) if local_transport else ADAPTERS["local"]
        self.claude = claude
        self.cancel = Event()
        self.checked, self.checking = {}, Lock()

    @property
    def subscription(self):
        """Startup needs no subscription if every role is local. An override still goes through ready()."""
        return self.cloud_consent or {role["provider"] for role in self.cfg.get("roles", {}).values()} == {"local"}

    def ready(self, model, cwd):
        """Consent, sign-in, mode and model for one call, checked before the call is counted.

        Status and catalog commands only: nothing here starts inference. A passed check is reused within this
        process for REUSE seconds and is never stored.
        """
        provider = model["provider"]
        require(provider == "local" or self.cloud_consent, SUBSCRIPTION_MISSING)
        require(provider != "claude" or self.claude, CLAUDE_MISSING)
        endpoint = None
        if provider == "local":
            spec = self.cfg["providers"].get(provider)
            require(valid_local(spec), "Configure a read-only local-loopback model in verrun.local.toml first")
            endpoint = spec["endpoint"]
        key = (provider, model["model"], model.get("effort"))
        if endpoint:
            key += (endpoint,)
        with self.checking:
            passed = self.checked.get(key)
        if passed and time.monotonic() - passed[0] < self.REUSE:
            return passed[1]
        if provider == "local":
            detail = self.local.check(endpoint, cwd, model)
        else:
            detail = ADAPTERS[provider].check(executable_for(self.cfg["providers"][provider]), cwd, model)
        with self.checking:
            self.checked[key] = (time.monotonic(), detail)
        return detail

    def invoke(self, role, model, prompt, cwd, schema):
        provider = model["provider"]
        detail = self.ready(model, cwd)
        spec = self.cfg["providers"][provider]
        adapter = ADAPTERS[provider]
        label = f"{provider.upper()}/{role}"
        effort = effort_of(model, adapter)
        ticker.say(f"[{label}] {model['model']} · {'effort ' + effort if effort else 'model preset'} · starting")
        ticker.say(f"[{label}] {detail}")
        settings = self.cfg["verrun"]
        if provider == "local":
            with ticker.track(label):
                return self.local.invoke(spec["endpoint"], model["model"], prompt, cwd, schema,
                                         settings["timeout_seconds"], self.cancel)
        argv = adapter.command(executable_for(spec), spec["arguments"], model, schema)
        result = run_streaming(argv, cwd, label, settings["timeout_seconds"], settings["heartbeat_seconds"],
                               adapter.prompt(prompt), environment(), self.cancel)
        if "requires approval" in result.stderr.lower() or "permission denied" in result.stderr.lower():
            ticker.say(f"[{label}] CLI reported permission restrictions; see local stderr evidence")
        return adapter.parse(result, model["model"])
