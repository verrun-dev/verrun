import sys
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, sha
from verrun.reverify import Decision, decide, reserve, write_attempt


class ReverifyTest(unittest.TestCase):
    def test_routes_are_fail_closed(self):
        def route(*paths):
            return decide({"content": "different", "differences": [{"path": p} for p in paths]},
                          ["tests/a.py"], ["src/a.py"]).route
        self.assertEqual(route(None), "fresh_red_green_inventory")
        self.assertEqual(route("tests/a.py"), "fresh_red_green_inventory")
        self.assertEqual(route("src/a.py"), "fresh_green_review")
        self.assertEqual(route("outside"), "parked")
        self.assertEqual(decide({"content": "match"}, [], []).route, "reuse_if_valid")

    def test_concurrent_reservations_are_distinct_and_never_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with ThreadPoolExecutor(max_workers=8) as pool:
                numbers = list(pool.map(lambda _: reserve(root)[0], range(20)))
            self.assertEqual(sorted(numbers), list(range(1, 21)))
            self.assertEqual(reserve(root)[0], 21)

    def test_previous_state_is_unchanged_and_unverified_attempt_never_claims_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state.json"
            state.write_bytes(b'{"historical":true}')
            result = write_attempt(root, state_bytes=state.read_bytes(), comparison={"content": "different"},
                                   decision=Decision("fresh_green_review", "changed production"))
            prior = root / "attempts/1/state.json"
            historical = prior.read_bytes()
            write_attempt(root, state_bytes=state.read_bytes(), comparison={"content": "different"},
                          decision=Decision("fresh_red_green_inventory", "changed tests"))
            self.assertEqual(state.read_bytes(), b'{"historical":true}')
            self.assertEqual(prior.read_bytes(), historical)
            self.assertEqual((result["status"], result["approval"]), ("PARKED_HUMAN", "NOT_APPROVED"))

    def test_tampered_evidence_cannot_be_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "report").write_bytes(b"tampered")
            with self.assertRaisesRegex(Blocked, "evidence differs"):
                write_attempt(root, state_bytes=b"{}", comparison={"content": "match"},
                              decision=Decision("reuse_if_valid", "same content and parent"),
                              evidence={"report": sha(b"untampered")})
            self.assertFalse((root / "attempts/1/state.json").exists())
            self.assertEqual(reserve(root)[0], 2)


if __name__ == "__main__":
    unittest.main()
