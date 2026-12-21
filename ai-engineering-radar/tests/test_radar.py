import sys
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import radar  # noqa: E402


class CanonicalUrlTests(unittest.TestCase):
    def test_ignores_scheme_case_default_port_fragment_and_tracking_parameters(self):
        first = "HTTPS://Example.COM:443/article/?utm_source=feed&b=2&a=1#details"
        second = "http://example.com:80/article?a=1&b=2&fbclid=ignored"

        self.assertEqual(radar.canonical_url_key(first), "example.com/article?a=1&b=2")
        self.assertEqual(radar.canonical_url_key(first), radar.canonical_url_key(second))

    def test_preserves_parameters_that_can_change_article_identity(self):
        self.assertNotEqual(
            radar.canonical_url_key("https://example.com/view?id=1"),
            radar.canonical_url_key("https://example.com/view?id=2"),
        )
        self.assertNotEqual(
            radar.canonical_url_key("https://example.com/article"),
            radar.canonical_url_key("https://www.example.com/article"),
        )

    def test_root_path_is_stable(self):
        self.assertEqual(radar.canonical_url_key("https://example.com"), "example.com/")
        self.assertEqual(radar.canonical_url_key("https://example.com/"), "example.com/")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.temporary.cleanup()

    def test_first_run_uses_seven_day_lookback(self):
        status = radar.ledger_status(self.home, self.now)

        self.assertFalse(status["ledger_exists"])
        official = next(item for item in status["sources"] if item["id"] == "anthropic-engineering")
        hacker_news = next(item for item in status["sources"] if item["id"] == "hacker-news")
        self.assertEqual(official["effective_start"], "2026-12-14T10:00:00Z")
        self.assertIsNone(hacker_news["effective_start"])

    def test_effective_start_is_union_of_last_success_and_lookback(self):
        old = radar.commit_run(
            self.home,
            {
                "run_id": "old",
                "completed_at": "2026-12-10T10:00:00Z",
                "articles": [],
                "sources": {"anthropic-engineering": "complete"},
            },
            self.now,
        )
        self.assertIn("anthropic-engineering", old["advanced_sources"])
        old_status = radar.ledger_status(self.home, self.now)
        old_source = next(item for item in old_status["sources"] if item["id"] == "anthropic-engineering")
        self.assertEqual(old_source["effective_start"], "2026-12-10T10:00:00Z")

        recent_home = self.home / "recent"
        radar.commit_run(
            recent_home,
            {
                "run_id": "recent",
                "completed_at": "2026-12-20T10:00:00Z",
                "articles": [],
                "sources": {"anthropic-engineering": "complete"},
            },
            self.now,
        )
        recent_status = radar.ledger_status(recent_home, self.now)
        recent_source = next(item for item in recent_status["sources"] if item["id"] == "anthropic-engineering")
        self.assertEqual(recent_source["effective_start"], "2026-12-14T10:00:00Z")

    def test_commit_records_articles_advances_only_complete_sources_and_is_idempotent(self):
        payload = {
            "run_id": "run-1",
            "completed_at": "2026-12-21T09:00:00Z",
            "articles": [
                {
                    "url": "https://example.com/post?utm_source=hn",
                    "title": "An engineering post",
                    "source_id": "anthropic-engineering",
                    "published_at": "2026-12-20",
                    "discussion_url": "https://news.ycombinator.com/item?id=123",
                }
            ],
            "sources": {
                "anthropic-engineering": "complete",
                "google-deepmind": "partial",
            },
        }

        first = radar.commit_run(self.home, payload, self.now)
        second = radar.commit_run(self.home, payload, self.now)
        ledger = radar.load_ledger(self.home)
        lookup = radar.lookup_urls(self.home, ["https://example.com/post", "https://example.com/new"])

        self.assertTrue(first["changed"])
        self.assertEqual(first["advanced_sources"], ["anthropic-engineering"])
        self.assertFalse(second["changed"])
        self.assertEqual(lookup[0]["known"], True)
        self.assertEqual(lookup[1]["known"], False)
        self.assertEqual(ledger["sources"]["anthropic-engineering"]["last_success_at"], "2026-12-21T09:00:00Z")
        self.assertNotIn("google-deepmind", ledger["sources"])
        self.assertEqual(ledger["runs"]["run-1"]["sources"]["google-deepmind"], "partial")

    def test_imported_history_deduplicates_without_advancing_a_source(self):
        imported = radar.import_history(
            self.home,
            [
                "https://example.com/a?utm_campaign=x",
                "https://example.com/a",
                "https://news.ycombinator.com/item?id=42",
            ],
            None,
            self.now,
        )

        self.assertEqual(imported["added"], 2)
        self.assertEqual(imported["known"], 1)
        self.assertTrue(radar.lookup_urls(self.home, ["https://example.com/a"])[0]["known"])
        self.assertEqual(radar.load_ledger(self.home)["sources"], {})

    def test_commit_rejects_an_article_already_reported_by_another_run(self):
        article = {
            "url": "https://example.com/same",
            "title": "Same",
            "source_id": "cursor",
            "published_at": None,
        }
        radar.commit_run(
            self.home,
            {"run_id": "one", "articles": [article], "sources": {"cursor": "complete"}},
            self.now,
        )

        with self.assertRaisesRegex(ValueError, "already in history"):
            radar.commit_run(
                self.home,
                {"run_id": "two", "articles": [article], "sources": {"cursor": "complete"}},
                self.now,
            )


class HackerNewsSnapshotTests(unittest.TestCase):
    def test_collects_only_the_requested_rank_prefix_in_order(self):
        identifiers = [101, 102, 103, 104]
        items = {
            identifier: {
                "id": identifier,
                "type": "story",
                "title": f"Story {identifier}",
                "url": f"https://example.com/{identifier}",
                "by": "author",
                "time": 1790000000 + identifier,
                "score": identifier,
                "descendants": 10,
            }
            for identifier in identifiers
        }

        def fetcher(url):
            if url == radar.HN_TOP_URL:
                return identifiers
            identifier = int(url.rsplit("/", 1)[1].removesuffix(".json"))
            return items[identifier]

        snapshot = radar.collect_hn_top(
            fetcher=fetcher,
            captured_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
            limit=3,
            workers=2,
        )

        self.assertTrue(snapshot["coverage"]["complete"])
        self.assertEqual(snapshot["coverage"]["retrieved"], 3)
        self.assertEqual([item["id"] for item in snapshot["items"]], [101, 102, 103])
        self.assertEqual(snapshot["items"][0]["hn_url"], "https://news.ycombinator.com/item?id=101")
        self.assertEqual(snapshot["missing"], [])

    def test_missing_items_and_short_ranking_are_explicit_coverage_gaps(self):
        def fetcher(url):
            if url == radar.HN_TOP_URL:
                return [201, 202]
            identifier = int(url.rsplit("/", 1)[1].removesuffix(".json"))
            if identifier == 202:
                raise RuntimeError("item timed out")
            return {"id": identifier, "type": "story", "title": "Available"}

        snapshot = radar.collect_hn_top(
            fetcher=fetcher,
            captured_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
            limit=3,
            workers=2,
        )

        self.assertFalse(snapshot["coverage"]["complete"])
        self.assertEqual(snapshot["coverage"]["retrieved"], 1)
        self.assertEqual([entry["rank"] for entry in snapshot["missing"]], [2, 3])
        self.assertEqual(snapshot["missing"][0]["id"], 202)
        self.assertIsNone(snapshot["missing"][1]["id"])

    def test_topstories_failure_is_recorded_instead_of_claiming_coverage(self):
        def fetcher(_url):
            raise RuntimeError("network unavailable")

        snapshot = radar.collect_hn_top(fetcher=fetcher, limit=100)

        self.assertFalse(snapshot["coverage"]["complete"])
        self.assertEqual(snapshot["items"], [])
        self.assertIn("network unavailable", snapshot["errors"][0])


if __name__ == "__main__":
    unittest.main()
