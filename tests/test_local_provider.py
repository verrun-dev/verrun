"""Fake loopback transport only. No server, network, model or provider CLI."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import onboarding
from verrun.core import Blocked, load_config, profile
from verrun.providers import Providers, SCHEMA

LOCAL = """[providers.local]
endpoint = "http://127.0.0.1:11434/v1"
permissions = "read-only"
authentication = "local-loopback"
default_model = "coder:7b"
"""
ROLE = """
[roles.refiner]
provider = "local"
model = "coder:7b"
"""


class LocalConfigTest(unittest.TestCase):
    def test_setup_and_doctor_only_need_the_local_model_catalog(self):
        cfg = self.config(LOCAL + '[display]\ndiff_viewer = "terminal"\n')
        said, prompts = [], []

        def ask(question):
            prompts.append(question)
            return "y" if "Write " in question else "n"

        def no_cli(argv, *args, **kwargs):
            raise AssertionError("cloud command started")

        with patch("verrun.provider_adapters.local.request", return_value=CATALOG) as request, \
                patch("verrun.onboarding.executable_for", side_effect=Blocked("no cloud CLI")), \
                patch("verrun.onboarding.sign_in_status", side_effect=no_cli):
            which = lambda name: "/bin/" + name if name != "brew" else None
            code = onboarding.setup(self.root, cfg, provider="local", ask=ask, out=said.append, which=which)
            self.assertEqual(code, 0, said)
            self.assertFalse(any("subscription" in question for question in prompts))
            self.assertIn("reviews in separate sessions", " ".join(" ".join(said).split()))
            saved = load_config(self.shared)
            self.assertEqual(onboarding.used_providers(saved), ["local"])
            found = onboarding.survey(self.root, saved, which, auth=True)
            self.assertTrue(onboarding.ready(found), found)
            self.assertIn("Local models only", onboarding.doctor_text(self.root, found))
            self.assertEqual([item.args[1] for item in request.call_args_list], ["/v1/models", "/v1/models"])
            request.return_value = {"data": []}
            self.assertFalse(onboarding.ready(onboarding.survey(self.root, saved, which, auth=True)))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / ".verrun").mkdir()
        self.shared = self.root / ".verrun/verrun.toml"
        self.shared.write_text((ROOT / "tests/fixtures/python-project/.verrun/verrun.toml").read_text())
        self.personal = self.root / ".verrun/verrun.local.toml"

    def config(self, personal=LOCAL + ROLE):
        self.personal.write_text(personal)
        return load_config(self.shared)

    def test_next_action_flags_follow_active_providers(self):
        from unittest.mock import Mock
        from verrun.views import live_flags

        flow = Mock()
        flow.cfg = {"verrun": {}}
        flow.data = {"stage": "IMPLEMENTATION"}
        flow.planned.return_value = flow.security_review.return_value = False
        def model(role):
            return {"provider": "local", "model": "synthetic"}
        flow.model_for.side_effect = model
        self.assertEqual(live_flags(flow), [])
        flow.model_for.side_effect = lambda role: {**model(role), "provider": "claude" if role == "developer" else "local"}
        self.assertEqual(live_flags(flow), ["--subscription-only", "--authorize-claude"])
        self.assertEqual(live_flags(flow, "local"), [])
        self.assertEqual(live_flags(flow, "codex"), ["--subscription-only"])

    def test_local_model_is_explicit_personal_and_keeps_review_independent(self):
        cfg = self.config()
        self.assertNotIn("local", load_config(self.shared, include_local=False)["providers"])
        self.assertEqual(profile(cfg, "refiner")["model"], "coder:7b")
        self.assertNotIn("effort", profile(cfg, "refiner"))
        self.assertEqual(cfg["pipelines"]["standard"]["independence"], "provider")
        with self.assertRaisesRegex(Blocked, "cross-provider"):
            self.config(LOCAL + ROLE.replace("refiner", "developer") + ROLE.replace("refiner", "code_reviewer"))
        self.shared.write_text(self.shared.read_text() + "\n" + LOCAL)
        with self.assertRaises(Blocked):
            self.config("")

    def test_version_control_cannot_supply_a_loopback_opt_in(self):
        (self.root / ".git").mkdir()
        with patch("verrun.core.git_read", return_value=b".verrun/verrun.local.toml\n"), self.assertRaises(Blocked):
            self.config()

    def test_init_cannot_get_a_loopback_opt_in_from_project_examples(self):
        (self.root / onboarding.EXAMPLE_FILE).write_text("# sample\n" + LOCAL + ROLE)
        self.assertNotIn("[providers.local]", onboarding.starter_text(self.root))

    def test_loopback_literals_only_no_userinfo_query_fragments_or_control_characters(self):
        for base in ("http://127.0.0.1:9000", "http://[::1]:8000/v1", "http://localhost:80/v1/"):
            with self.subTest(base=base):
                self.config(LOCAL.replace("http://127.0.0.1:11434/v1", base))
        for url in ("http://127.0.0.1.evil:11434", "http://localhost@evil:123", "http://me@127.0.0.1:123",
                    "http://127.0.0.1:123/?token=z", "http://[::ffff:7f00:1]:90", "http://0.0.0.0:9",
                    "https://localhost:90/", "http://127.0.0.1:100000/", "http://[::1]:8020/#fragment",
                    "http://127.0.1:12/", "http://localhost:0", "http://localhost:123/v1/completions",
                    "http://local\\nhost:20", "http://[::1]evil:8888"):
            with self.subTest(url=url), self.assertRaises(Blocked):
                self.config(LOCAL.replace("http://127.0.0.1:11434/v1", url))

    def test_keys_tokens_writes_shell_and_spending_are_never_enabled(self):
        for change in (LOCAL + 'api_key = "fake"\n', LOCAL + 'token = "fake"\n', LOCAL + 'arguments = []\n',
                       LOCAL.replace("read-only", "write"), LOCAL.replace("local-loopback", "api"),
                       LOCAL + "[budget]\nallow_paid_apis = true\n", LOCAL + ROLE + 'effort = "high"\n'):
            with self.subTest(change=change), self.assertRaises(Blocked):
                self.config(change)

    def test_external_calls_still_require_subscriptions_when_every_role_is_local(self):
        cfg = self.config()
        sections, reduced = onboarding.local_sections(cfg, ["local"])
        self.assertCountEqual(reduced, ["fast", "standard"])
        cfg = self.config(LOCAL + ROLE + "\n".join(sections))
        self.assertFalse(onboarding.missing_consents({}, ["local"]))
        self.assertTrue(Providers(cfg).subscription)
        with self.assertRaisesRegex(Blocked, "subscription"):
            Providers(cfg).ready(profile(load_config(self.shared, include_local=False), "developer"), self.root)


def reply(data=None, *, calls=None):
    message = {"role": "assistant", "content": json.dumps(data)}
    if calls:
        message["tool_calls"] = [
            {"id": f"read_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(values)}}
            for i, (name, values) in enumerate(calls)]
    return {"model": "coder:7b", "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            "choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}]}


ANSWER = {"report": "OK", "verdict": "APPROVED", "changes": []}
CATALOG = {"data": [{"id": "coder:7b"}]}


class LocalHttpTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shared = self.root / "verrun.toml"
        self.shared.write_text((ROOT / "tests/fixtures/python-project/.verrun/verrun.toml").read_text())
        (self.root / "verrun.local.toml").write_text(LOCAL + ROLE)
        self.cfg = load_config(self.shared)
        self.schema = self.root / "schema.json"
        self.schema.write_text(json.dumps(SCHEMA))
        self.cwd = self.root / "snapshot"
        (self.cwd / "src").mkdir(parents=True)
        (self.cwd / "src/read.py").write_text("def total():\n    return 1\n")
        self.requests = []
        self.enterContext(patch("verrun.providers.ticker.say"))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("no sockets")))

    def call(self, *replies, prompt="Check totals"):
        results = iter([CATALOG, *replies])

        def fake(endpoint, route, data, timeout):
            self.assertGreater(timeout, 0)
            self.requests.append((endpoint, route, json.loads(json.dumps(data))))
            return next(results)

        providers = Providers(self.cfg, local_transport=fake)
        return providers.invoke("refiner", profile(self.cfg, "refiner"), prompt, self.cwd, self.schema)

    def test_tools_are_local_to_one_call_and_the_final_json_is_schema_bound(self):
        result = self.call(reply(calls=[("list_files", {}), ("search_text", {"text": "def total"})]),
                           reply(calls=[("read_file", {"path": "src/read.py"})]), reply(ANSWER))
        self.assertEqual(result.data, ANSWER)
        self.assertEqual(result.usage["input_tokens"], 36)
        self.assertEqual(result.usage["output_tokens"], 9)
        self.assertEqual(result.usage["tool_calls"], 3)
        self.assertEqual(self.requests[0][1:], ("/v1/models", None))
        self.assertEqual(self.requests[-1][1], "/v1/chat/completions")
        final = self.requests[-1][2]
        self.assertEqual(final["response_format"]["json_schema"]["schema"], SCHEMA)
        outputs = [m["content"] for m in final["messages"] if m["role"] == "tool"]
        self.assertIn("src/read.py", outputs[0])
        self.assertIn("def total", outputs[1])
        self.assertIn("return 1", outputs[2])
        self.assertNotIn("return 1", result.process.stdout)
        self.assertNotIn(str(self.root), json.dumps(self.requests))
        self.call(reply(ANSWER))
        self.assertFalse(any(m["role"] == "tool" for m in self.requests[-1][2]["messages"]))

    def test_path_escape_and_non_read_tools_are_denied(self):
        (self.cwd / "link").symlink_to(self.root)
        (self.cwd / "alias").symlink_to(self.root / "schema.json")
        for name, args in [("read_file", {"path": path}) for path in ("../schema.json", "/etc/hosts",
                           "link/schema.json", "alias", ".env", ".git/config", "src/../x")] + [
                           ("write_file", {"path": "src/read.py"}), ("search_text", {"text": "x", "path": ".."}),
                           ("list_files", {"path": "link"}), ("shell", {})]:
            with self.subTest(name=name, args=args), self.assertRaises(Blocked):
                self.call(reply(calls=[(name, args)]))
        self.assertIn("return 1", (self.cwd / "src/read.py").read_text())

    def test_model_cannot_extend_the_tool_budget_or_lie_about_the_schema(self):
        tool = reply(calls=[("list_files", {})])
        with self.assertRaisesRegex(Blocked, "tool limit"):
            self.call(*([tool] * 9))
        self.assertLessEqual(len(self.requests), 10)
        for answer in ([ANSWER], {**ANSWER, "extra": True}, {**ANSWER, "verdict": "OK"},
                       {"report": "ok"}, {**ANSWER, "changes": [{"path": "../forbidden"}]},
                       {**ANSWER, "changes": None}, {**ANSWER, "report": 1}):
            with self.subTest(answer=answer), self.assertRaisesRegex(Blocked, "schema"):
                self.call(reply(answer))
        with self.assertRaisesRegex(Blocked, "model"):
            self.call({**reply(ANSWER), "model": "other"})

    def test_an_invalid_local_endpoint_does_not_reach_even_the_fake_transport(self):
        self.cfg["providers"]["local"]["endpoint"] = "http://elsewhere:1234"
        with self.assertRaises(Blocked):
            self.call(reply(ANSWER))
        self.assertEqual(self.requests, [])

    def test_http_transport_refuses_redirects_and_does_not_inherit_proxy_or_credentials(self):
        from verrun.provider_adapters.local import request
        with patch.dict("os.environ", {"HTTP_PROXY": "http://example.org", "OPENAI_API_KEY": "secret"}), \
                patch("verrun.provider_adapters.local.HTTPConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value.status = 302
            with self.assertRaisesRegex(Blocked, "302"):
                request("http://localhost:11434/v1", "/v1/models", None, 3)
            factory.assert_called_once_with("127.0.0.1", 11434, timeout=3)
            self.assertEqual(connection.request.call_count, 1)
            self.assertNotIn("secret", str(connection.request.call_args))
            self.assertNotIn("Authorization", str(connection.request.call_args))

    def test_response_errors_do_not_fall_back_to_cli_or_log_partial_usage_as_a_total(self):
        partial = reply(ANSWER)
        partial.pop("usage")
        result = self.call(reply(calls=[("list_files", {})]), partial)
        self.assertEqual(result.usage, {"requests": 2, "tool_calls": 1})
        for broken in ({"model": "coder:7b", "choices": []}, {"error": "bad server"},
                       {**reply(ANSWER), "choices": [{"message": {"role": "assistant", "content": "{"},
                                                       "finish_reason": "stop"}]}):
            with self.subTest(broken=broken), self.assertRaises(Blocked):
                self.call(broken)

    def test_snapshot_tools_never_read_special_files_or_hard_links(self):
        from verrun.provider_adapters.local import tool
        os.mkfifo(self.cwd / "pipe")
        os.link(self.root / "schema.json", self.cwd / "outside")
        for path in ("outside", "pipe"):
            with self.subTest(path=path), self.assertRaises(Blocked):
                tool(self.cwd, "read_file", {"path": path})
        self.assertNotIn("verdict", tool(self.cwd, "search_text", {"text": "verdict"}))
        self.assertNotIn("outside", tool(self.cwd, "list_files", {}))

    def test_known_credentials_are_masked_before_context_reaches_the_transport(self):
        secret = "sk-" + "abcde" * 8
        (self.cwd / "src/token.py").write_text("credential = " + secret)
        self.call(reply(calls=[("read_file", {"path": "src/token.py"}),
                               ("search_text", {"text": "credential"})]), reply(ANSWER),
                  prompt="Check " + secret)
        self.assertNotIn(secret, json.dumps(self.requests))
        last = self.requests[-1][2]["messages"]
        self.assertIn("[redacted]", last[0]["content"])
        for result in [item for item in last if item["role"] == "tool"]:
            self.assertIn("[redacted]", result["content"])

    def test_unknown_model_stops_before_inference(self):
        from verrun.provider_adapters.local import LocalHttpProvider
        with patch("verrun.provider_adapters.local.request", return_value=CATALOG) as send:
            with self.assertRaisesRegex(Blocked, "missing"):
                LocalHttpProvider().check(self.cfg["providers"]["local"]["endpoint"], self.cwd, {"model": "unknown"})
            self.assertEqual([item.args[1] for item in send.call_args_list], ["/v1/models"])

    def test_schema_variants_and_bounded_text_reads(self):
        from verrun.provider_adapters.local import READ_LIMIT, matches, tool
        from verrun.intake import REFINEMENT
        from verrun.rules import findings_schema
        (self.cwd / "src/large.py").write_bytes(b"x" * (2 * READ_LIMIT))
        self.assertEqual(len(tool(self.cwd, "read_file", {"path": "src/large.py"})), READ_LIMIT)
        self.assertTrue(matches(None, REFINEMENT["properties"]["red_suite"]))
        self.assertFalse(matches(3, REFINEMENT["properties"]["red_suite"]))
        options = {"anyOf": [{"type": "boolean"}, {"type": "string"}]}
        self.assertTrue(matches(True, options))
        self.assertFalse(matches(1, options))
        finding = {"text": "problem", "severity": "note", "edits": None, "origin": None}
        self.assertTrue(matches([finding], findings_schema(False)))
        self.assertFalse(matches([finding] * 30, findings_schema(False)))

    def test_cancellation_during_a_request_discards_the_answer(self):
        from verrun.providers import ProcessFailure

        def cancelling(endpoint, route, data, timeout):
            if data is None:
                return CATALOG
            providers.cancel.set()
            return reply(ANSWER)

        providers = Providers(self.cfg, local_transport=cancelling)
        with self.assertRaises(ProcessFailure) as stopped:
            providers.invoke("refiner", profile(self.cfg, "refiner"), "Review", self.cwd, self.schema)
        self.assertEqual(stopped.exception.kind, "cancelled")
