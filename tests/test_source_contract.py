"""The gather source list and the provenance contract must name the same sources."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gather  # noqa: E402
import publication_checks  # noqa: E402


class SourceContractTests(unittest.TestCase):
    def test_contract_matches_the_gathered_sources(self):
        gathered = {name for name, _cmd, _env in gather._sources("unused")}
        self.assertEqual(gathered, publication_checks.EXPECTED_SOURCES)

    def test_reddit_is_not_gathered(self):
        self.assertNotIn("reddit", {name for name, _cmd, _env in gather._sources("unused")})


if __name__ == "__main__":
    unittest.main()
