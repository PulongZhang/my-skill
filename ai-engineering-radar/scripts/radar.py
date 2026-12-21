#!/usr/bin/env python3
"""Capture HN top stories and maintain the radar's deduplication ledger."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, urlopen


SKILL_ROOT = Path(__file__).resolve().parents[1]
SOURCES_FILE = SKILL_ROOT / "references" / "sources.json"
HN_TOP_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{}.json"
HN_DISCUSSION_URL = "https://news.ycombinator.com/item?id={}"
HN_LIMIT = 100
LOOKBACK = timedelta(days=7)
TRACKING_PARAMETERS = {
    "_hsenc",
    "_hsmi",
    "dclid",
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "mkt_tok",
    "msclkid",
    "twclid",
    "vero_conv",
    "vero_id",
}
SOURCE_STATUSES = {"complete", "partial", "unavailable", "not_checked"}
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_timestamp(value: str, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an ISO-8601 timestamp with a timezone")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} is not a valid ISO-8601 timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def load_catalog() -> Dict[str, Any]:
    catalog = read_json(SOURCES_FILE)
    if not isinstance(catalog, dict) or not isinstance(catalog.get("groups"), list):
        raise ValueError(f"invalid source catalog: {SOURCES_FILE}")
    return catalog


def catalog_sources() -> List[Dict[str, Any]]:
    return [source for group in load_catalog()["groups"] for source in group["sources"]]


def resolve_home(value: Optional[str]) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    configured = os.environ.get("AI_RADAR_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path.home() / ".ai-engineering-radar").resolve()


def _is_tracking_parameter(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith("utm_") or lowered in TRACKING_PARAMETERS


def canonical_url_key(value: str) -> str:
    """Return a conservative identity key for an HTTP(S) article URL."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("URL must be a non-empty string")
    parts = urlsplit(value.strip())
    if parts.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"only http:// and https:// URLs are supported: {value}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs containing credentials are not supported")
    if not parts.hostname:
        raise ValueError(f"URL has no host: {value}")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"URL has an invalid port: {value}") from exc

    host = parts.hostname.rstrip(".").lower()
    if ":" in host:
        host = f"[{host}]"
    else:
        host = host.encode("idna").decode("ascii")
    scheme = parts.scheme.lower()
    if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"

    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    parameters = [
        (name, item)
        for name, item in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_tracking_parameter(name)
    ]
    parameters.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(parameters, doseq=True)
    return f"{host}{path}" + (f"?{query}" if query else "")


def empty_ledger() -> Dict[str, Any]:
    return {"schema_version": 1, "seen": {}, "sources": {}, "runs": {}}


def ledger_path(home: Path) -> Path:
    return home / "ledger.json"


def load_ledger(home: Path) -> Dict[str, Any]:
    path = ledger_path(home)
    if not path.exists():
        return empty_ledger()
    ledger = read_json(path)
    if not isinstance(ledger, dict) or ledger.get("schema_version") != 1:
        raise ValueError(f"unsupported ledger format: {path}")
    for key in ("seen", "sources", "runs"):
        if not isinstance(ledger.get(key), dict):
            raise ValueError(f"ledger field {key!r} must be an object: {path}")
    return ledger


def ledger_status(home: Path, now: datetime) -> Dict[str, Any]:
    ledger = load_ledger(home)
    lookback_start = now - LOOKBACK
    sources = []
    for source in catalog_sources():
        source_id = source["id"]
        source_record = ledger["sources"].get(source_id, {})
        last_success = source_record.get("last_success_at")
        if source["mode"] == "snapshot":
            effective_start = None
        elif last_success:
            effective_start = format_timestamp(min(parse_timestamp(last_success, "last_success_at"), lookback_start))
        else:
            effective_start = format_timestamp(lookback_start)
        sources.append(
            {
                "id": source_id,
                "mode": source["mode"],
                "last_success_at": last_success,
                "effective_start": effective_start,
            }
        )
    return {
        "home": str(home),
        "ledger_exists": ledger_path(home).exists(),
        "known_articles": len(ledger["seen"]),
        "now": format_timestamp(now),
        "sources": sources,
    }


def lookup_urls(home: Path, urls: Iterable[str]) -> List[Dict[str, Any]]:
    ledger = load_ledger(home)
    results = []
    for url in urls:
        key = canonical_url_key(url)
        record = ledger["seen"].get(key)
        results.append(
            {
                "url": url,
                "key": key,
                "known": record is not None,
                "first_reported_at": record.get("first_reported_at") if record else None,
            }
        )
    return results


def import_history(home: Path, urls: Iterable[str], reported_at: Optional[str], imported_at: datetime) -> Dict[str, Any]:
    ledger = load_ledger(home)
    reported_timestamp = format_timestamp(parse_timestamp(reported_at, "reported_at")) if reported_at else None
    added = 0
    known = 0
    for url in urls:
        key = canonical_url_key(url)
        if key in ledger["seen"]:
            known += 1
            continue
        ledger["seen"][key] = {
            "original_url": url,
            "canonical_key": key,
            "title": None,
            "source_id": None,
            "published_at": None,
            "first_reported_at": reported_timestamp,
            "first_imported_at": format_timestamp(imported_at),
            "reported_by": [],
        }
        added += 1
    if added:
        write_json_atomic(ledger_path(home), ledger)
    return {"added": added, "known": known, "known_articles": len(ledger["seen"]), "ledger": str(ledger_path(home))}


def _validate_article(raw: Any, valid_source_ids: set) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("each reported article must be an object")
    url = raw.get("url")
    title = raw.get("title")
    source_id = raw.get("source_id")
    if not isinstance(url, str):
        raise ValueError("reported article url must be a string")
    key = canonical_url_key(url)
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"reported article needs a title: {url}")
    if not isinstance(source_id, str) or source_id not in valid_source_ids:
        raise ValueError(f"unknown source_id for reported article: {source_id!r}")
    published_at = raw.get("published_at")
    if published_at is not None:
        if not isinstance(published_at, str) or not DATE_PATTERN.match(published_at):
            raise ValueError(f"published_at must be YYYY-MM-DD or null: {url}")
        try:
            date.fromisoformat(published_at)
        except ValueError as exc:
            raise ValueError(f"invalid published_at for {url}: {published_at}") from exc
    discussion_url = raw.get("discussion_url")
    if discussion_url is not None:
        canonical_url_key(discussion_url)
    record = {
        "url": url,
        "canonical_key": key,
        "title": title.strip(),
        "source_id": source_id,
        "published_at": published_at,
    }
    if discussion_url is not None:
        record["discussion_url"] = discussion_url
    return record


def commit_run(home: Path, payload: Any, completed_default: datetime) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("run payload must be a JSON object")
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    ledger = load_ledger(home)
    if run_id in ledger["runs"]:
        return {"changed": False, "run_id": run_id, "known_articles": len(ledger["seen"])}

    completed_value = payload.get("completed_at")
    completed_at = parse_timestamp(completed_value, "completed_at") if completed_value else completed_default
    completed_text = format_timestamp(completed_at)
    valid_source_ids = {source["id"] for source in catalog_sources()}
    raw_articles = payload.get("articles")
    if not isinstance(raw_articles, list):
        raise ValueError("articles must be an array")
    articles = [_validate_article(article, valid_source_ids) for article in raw_articles]
    keys = [article["canonical_key"] for article in articles]
    if len(keys) != len(set(keys)):
        raise ValueError("run payload contains the same article URL more than once")
    already_known = [article["url"] for article in articles if article["canonical_key"] in ledger["seen"]]
    if already_known:
        raise ValueError(f"reported article is already in history: {already_known[0]}")

    raw_sources = payload.get("sources", {})
    if not isinstance(raw_sources, dict):
        raise ValueError("sources must be an object keyed by source id")
    unknown_sources = sorted(set(raw_sources) - valid_source_ids)
    if unknown_sources:
        raise ValueError(f"unknown source id in run payload: {unknown_sources[0]}")
    statuses = {}
    for source in catalog_sources():
        source_id = source["id"]
        status = raw_sources.get(source_id, "not_checked")
        if not isinstance(status, str) or status not in SOURCE_STATUSES:
            raise ValueError(f"invalid status for {source_id}: {status!r}")
        statuses[source_id] = status

    for article in articles:
        key = article["canonical_key"]
        ledger["seen"][key] = {
            "original_url": article["url"],
            "canonical_key": key,
            "title": article["title"],
            "source_id": article["source_id"],
            "published_at": article["published_at"],
            "discussion_url": article.get("discussion_url"),
            "first_reported_at": completed_text,
            "first_imported_at": None,
            "reported_by": [run_id],
        }

    advanced = []
    for source_id, status in statuses.items():
        if status != "complete":
            continue
        previous = ledger["sources"].get(source_id, {}).get("last_success_at")
        if previous is None or completed_at > parse_timestamp(previous, "last_success_at"):
            ledger["sources"][source_id] = {"last_success_at": completed_text, "last_run_id": run_id}
            advanced.append(source_id)

    ledger["runs"][run_id] = {
        "completed_at": completed_text,
        "articles": keys,
        "sources": statuses,
    }
    write_json_atomic(ledger_path(home), ledger)
    return {
        "changed": True,
        "run_id": run_id,
        "reported": len(articles),
        "known_articles": len(ledger["seen"]),
        "advanced_sources": advanced,
        "ledger": str(ledger_path(home)),
    }


def fetch_json(url: str, timeout: float = 10.0, attempts: int = 3) -> Any:
    last_error: Optional[BaseException] = None
    for attempt in range(attempts):
        try:
            request = Request(url, headers={"User-Agent": "ai-engineering-radar/0.1"})
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            last_error = exc
            if exc.code < 500 and exc.code != 429:
                break
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(0.5 * (2**attempt))
    raise RuntimeError(f"request failed for {url}: {last_error}")


def _hn_item(rank: int, identifier: int, item: Any) -> Dict[str, Any]:
    if not isinstance(item, dict) or item.get("id") != identifier or item.get("deleted"):
        raise ValueError("item is missing, deleted, or has an unexpected id")
    unix_time = item.get("time")
    submitted_at = None
    if isinstance(unix_time, (int, float)):
        submitted_at = format_timestamp(datetime.fromtimestamp(unix_time, timezone.utc))
    return {
        "rank": rank,
        "id": identifier,
        "type": item.get("type"),
        "title": item.get("title"),
        "url": item.get("url"),
        "hn_url": HN_DISCUSSION_URL.format(identifier),
        "by": item.get("by"),
        "submitted_at": submitted_at,
        "score": item.get("score"),
        "comments": item.get("descendants"),
        "text": item.get("text"),
    }


def collect_hn_top(
    fetcher: Callable[[str], Any] = fetch_json,
    captured_at: Optional[datetime] = None,
    limit: int = HN_LIMIT,
    workers: int = 8,
) -> Dict[str, Any]:
    captured = (captured_at or utc_now()).astimezone(timezone.utc).replace(microsecond=0)
    snapshot: Dict[str, Any] = {
        "schema_version": 1,
        "captured_at": format_timestamp(captured),
        "source": HN_TOP_URL,
        "requested": limit,
        "ranking_ids": [],
        "items": [],
        "missing": [],
        "errors": [],
        "coverage": {"requested": limit, "retrieved": 0, "complete": False},
    }
    try:
        identifiers = fetcher(HN_TOP_URL)
    except Exception as exc:  # The snapshot records the failure instead of losing the run.
        snapshot["errors"].append(f"topstories request failed: {exc}")
        return snapshot
    if not isinstance(identifiers, list):
        snapshot["errors"].append("topstories response is not an array")
        return snapshot
    selected = identifiers[:limit]
    if any(not isinstance(identifier, int) or identifier <= 0 for identifier in selected):
        snapshot["errors"].append("topstories response contains a non-integer id")
        return snapshot
    snapshot["ranking_ids"] = selected
    by_rank: Dict[int, Dict[str, Any]] = {}
    failures: Dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(selected) or 1))) as executor:
        future_ranks = {
            executor.submit(fetcher, HN_ITEM_URL.format(identifier)): (rank, identifier)
            for rank, identifier in enumerate(selected, start=1)
        }
        for future in as_completed(future_ranks):
            rank, identifier = future_ranks[future]
            try:
                by_rank[rank] = _hn_item(rank, identifier, future.result())
            except Exception as exc:
                failures[rank] = str(exc)
    snapshot["items"] = [by_rank[rank] for rank in sorted(by_rank)]
    missing = [
        {"rank": rank, "id": identifier, "error": failures.get(rank, "item was not retrieved")}
        for rank, identifier in enumerate(selected, start=1)
        if rank not in by_rank
    ]
    for rank in range(len(selected) + 1, limit + 1):
        missing.append({"rank": rank, "id": None, "error": "topstories returned fewer ids than requested"})
    snapshot["missing"] = missing
    retrieved = len(by_rank)
    snapshot["coverage"] = {
        "requested": limit,
        "retrieved": retrieved,
        "complete": len(selected) == limit and retrieved == limit and not failures,
    }
    return snapshot


def _snapshot_path(home: Path, snapshot: Dict[str, Any], requested_path: Optional[str]) -> Path:
    if requested_path:
        return Path(requested_path).expanduser().resolve()
    stamp = snapshot["captured_at"].replace("-", "").replace(":", "")
    return home / "snapshots" / f"hn-top100-{stamp}.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    hn_parser = subparsers.add_parser("hn-top", help="capture the current Hacker News top 100")
    hn_parser.add_argument("--home", help="state directory; defaults to AI_RADAR_HOME or ~/.ai-engineering-radar")
    hn_parser.add_argument("--output", help="snapshot path; defaults to <home>/snapshots/...")

    ledger_parser = subparsers.add_parser("ledger", help="query or update the persistent history ledger")
    ledger_subparsers = ledger_parser.add_subparsers(dest="ledger_command", required=True)

    status_parser = ledger_subparsers.add_parser("status", help="show checkpoint and effective lookback windows")
    status_parser.add_argument("--home", help="state directory")
    status_parser.add_argument("--now", help="ISO-8601 time with timezone, for deterministic inspection")

    lookup_parser = ledger_subparsers.add_parser("lookup", help="canonicalize direct article URLs and check history")
    lookup_parser.add_argument("urls", nargs="+")
    lookup_parser.add_argument("--home", help="state directory")

    import_parser = ledger_subparsers.add_parser("import", help="import direct article URLs from historical reports")
    import_parser.add_argument("urls", nargs="+")
    import_parser.add_argument("--home", help="state directory")
    import_parser.add_argument("--reported-at", help="when the historical item was reported; omit if unknown")

    commit_parser = ledger_subparsers.add_parser("commit", help="record one completed radar run")
    commit_parser.add_argument("payload", help="JSON run payload created after the report is ready")
    commit_parser.add_argument("--home", help="state directory")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "hn-top":
            home = resolve_home(args.home)
            snapshot = collect_hn_top()
            destination = _snapshot_path(home, snapshot, args.output)
            write_json_atomic(destination, snapshot)
            print(str(destination))
            return 0 if snapshot["coverage"]["complete"] else 2

        home = resolve_home(args.home)
        now = parse_timestamp(args.now, "--now") if getattr(args, "now", None) else utc_now()
        if args.ledger_command == "status":
            print_json(ledger_status(home, now))
        elif args.ledger_command == "lookup":
            print_json(lookup_urls(home, args.urls))
        elif args.ledger_command == "import":
            print_json(import_history(home, args.urls, args.reported_at, now))
        elif args.ledger_command == "commit":
            payload = read_json(Path(args.payload).expanduser().resolve())
            print_json(commit_run(home, payload, now))
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"radar.py: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
