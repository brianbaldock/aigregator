"""Loader coverage for Reddit-shared project rows. Nothing fetches them any more."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from project_discovery import PROJECT_SUB, load_projects  # noqa: E402

NOW = datetime(2026, 10, 7, 3, tzinfo=timezone.utc)


class RedditProjectTests(unittest.TestCase):
    def test_loader_emits_attributed_canonical_project_once(self):
        rows = [{"subreddit": PROJECT_SUB, "published": "2026-10-07T02:00:00+00:00",
                 "title": "Synthetic AI project post",
                 "url": "https://www.reddit.com/r/BestGitHubRepos/comments/synthetic",
                 "project_urls": ["https://github.com/Owner/Repo", "https://github.com/owner/repo/"]}]
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "reddit_items.json").write_text(json.dumps(rows))
            projects = load_projects(directory, NOW)
        self.assertEqual(len(projects), 1)
        project = projects[0]
        self.assertEqual(project["url"], "https://github.com/Owner/Repo")
        self.assertEqual(project["title"], "Owner/Repo")
        self.assertEqual(project["source"], "GitHub:Owner/Repo")
        self.assertEqual(project["published_kind"], "discovery_post")
        self.assertEqual(project["discovery_source"], "r/BestGitHubRepos")
        self.assertTrue(project["requires_ai_review"])
        self.assertIn("Shared on r/BestGitHubRepos:", project["summary"])
        self.assertEqual(project["flags"], [])

    def test_loader_rejects_stale_future_missing_and_malformed_candidates(self):
        rows = [
            {"subreddit": PROJECT_SUB, "published": value, "project_urls": urls}
            for value, urls in [
                ("2026-10-05T00:00:00Z", ["https://github.com/A/Stale"]),
                ("2026-10-08T00:00:00Z", ["https://github.com/A/Future"]),
                ("", ["https://github.com/A/Missing"]),
                ("2026-10-07T02:00:00Z", ["https://github.com/A/Repo/issues/1"]),
            ]
        ]
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "reddit_items.json").write_text(json.dumps(rows))
            self.assertEqual(load_projects(directory, NOW), [])


if __name__ == "__main__":
    unittest.main()
