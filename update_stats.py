#!/usr/bin/env python3
"""Snapshot LaMaTH GitHub traffic and release download statistics.

GitHub's repository traffic endpoints expose a rolling 14-day window. Daily
counts are merged by UTC date, making repeated runs idempotent. Release asset
download_count values are cumulative per asset and are refreshed directly.

Environment:
    TRAFFIC_TOKEN       Fine-grained PAT with Administration: read access.
    GITHUB_REPOSITORY   Optional owner/repository override (Actions sets this).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_REPO = "ColinRobertCampbell/LaMaTH"
API_VERSION = "2026-03-10"
ROOT = Path(__file__).resolve().parent


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read valid JSON from {path.name}: {exc}") from exc


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except OSError:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise


def api_get(url: str, token: str | None = None) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "LaMaTH-repository-statistics",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 403:
            raise RuntimeError(
                "GitHub denied access. TRAFFIC_TOKEN must have repository "
                "Administration: read permission and access to this repository. "
                f"API response: {body}"
            ) from exc
        raise RuntimeError(f"GitHub API returned HTTP {exc.code}: {body}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not contact GitHub API: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Could not read GitHub API response: {exc}") from exc


def fetch_traffic(repo: str, metric: str, token: str) -> dict[str, Any]:
    payload = api_get(
        f"https://api.github.com/repos/{repo}/traffic/{metric}?per=day", token
    )
    rows_key = "views" if metric == "views" else "clones"
    if not isinstance(payload, dict) or not isinstance(payload.get(rows_key), list):
        raise RuntimeError(f"GitHub returned an unexpected {metric} response.")
    return payload


def fetch_list_endpoint(repo: str, endpoint: str, token: str) -> list[dict[str, Any]]:
    payload = api_get(f"https://api.github.com/repos/{repo}/traffic/{endpoint}", token)
    if not isinstance(payload, list) or any(not isinstance(x, dict) for x in payload):
        raise RuntimeError(f"GitHub returned an unexpected {endpoint} response.")
    return payload


def fetch_release_downloads(repo: str, token: str) -> dict[str, Any]:
    releases: list[dict[str, Any]] = []
    page = 1
    while True:
        url = "https://api.github.com/repos/{}/releases?{}".format(
            repo, urlencode({"per_page": 100, "page": page})
        )
        batch = api_get(url, token)
        if not isinstance(batch, list):
            raise RuntimeError("GitHub returned an unexpected releases response.")
        for release in batch:
            if not isinstance(release, dict):
                continue
            assets = []
            for asset in release.get("assets", []):
                if not isinstance(asset, dict):
                    continue
                assets.append({
                    "id": asset.get("id"),
                    "name": asset.get("name"),
                    "download_count": int(asset.get("download_count") or 0),
                    "browser_download_url": asset.get("browser_download_url"),
                })
            releases.append({
                "id": release.get("id"),
                "tag_name": release.get("tag_name"),
                "name": release.get("name"),
                "published_at": release.get("published_at"),
                "html_url": release.get("html_url"),
                "assets": assets,
                "download_count": sum(a["download_count"] for a in assets),
            })
        if len(batch) < 100:
            break
        page += 1

    return {
        "total_downloads": sum(r["download_count"] for r in releases),
        "release_count": len(releases),
        "asset_count": sum(len(r["assets"]) for r in releases),
        "releases": releases,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def daily_counts(payload: dict[str, Any], metric: str) -> dict[str, int]:
    rows_key = "views" if metric == "views" else "clones"
    result: dict[str, int] = {}
    for row in payload[rows_key]:
        if not isinstance(row, dict) or "timestamp" not in row:
            raise RuntimeError(f"GitHub returned a malformed daily {metric} record.")
        timestamp = str(row["timestamp"])
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RuntimeError(f"Invalid {metric} timestamp: {timestamp}") from exc
        if parsed.tzinfo is None:
            raise RuntimeError(f"{metric.title()} timestamp has no timezone: {timestamp}")
        day = parsed.astimezone(timezone.utc).date().isoformat()
        count = row.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RuntimeError(f"Invalid {metric} count for {day}: {count!r}")
        result[day] = count
    return result


def load_history(path: Path, legacy_total: int = 0) -> dict[str, Any]:
    history = read_json(path, None)
    if history is None:
        return {"version": 1, "baseline_total": legacy_total, "daily_counts": {}}
    if not isinstance(history, dict) or history.get("version") != 1:
        raise RuntimeError(f"{path.name} has an unsupported or invalid format.")
    baseline = history.get("baseline_total")
    daily = history.get("daily_counts")
    if isinstance(baseline, bool) or not isinstance(baseline, int) or baseline < 0:
        raise RuntimeError(f"{path.name} has an invalid baseline_total.")
    if not isinstance(daily, dict):
        raise RuntimeError(f"{path.name} has an invalid daily_counts object.")
    for day, count in daily.items():
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid date in {path.name}: {day!r}") from exc
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RuntimeError(f"Invalid count in {path.name} for {day}: {count!r}")
    return history


def rolling_value(payload: dict[str, Any], key: str, rows_key: str) -> int:
    value = payload.get(key)
    if value is None:
        value = sum(int(row.get("count", 0)) for row in payload[rows_key])
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError(f"GitHub returned an invalid {key}: {value!r}")
    return value


def main() -> int:
    token = os.environ.get("TRAFFIC_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Error: set TRAFFIC_TOKEN before running this script.", file=sys.stderr)
        return 1
    repo = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO).strip()
    if repo.count("/") != 1 or any(p in ("", ".", "..") for p in repo.split("/")):
        print(f"Error: invalid repository name: {repo!r}", file=sys.stderr)
        return 1

    try:
        views = fetch_traffic(repo, "views", token)
        clones = fetch_traffic(repo, "clones", token)
        referrers = fetch_list_endpoint(repo, "popular/referrers", token)
        popular_paths = fetch_list_endpoint(repo, "popular/paths", token)
        downloads = fetch_release_downloads(repo, token)

        legacy = read_json(ROOT / "all_time.json", {"all_time": 0})
        legacy_clones = legacy.get("all_time", 0) if isinstance(legacy, dict) else 0
        if isinstance(legacy_clones, bool) or not isinstance(legacy_clones, int) or legacy_clones < 0:
            raise RuntimeError("all_time.json has an invalid all_time clone total.")

        clone_history = load_history(ROOT / "clone_history.json", legacy_clones)
        view_history = load_history(ROOT / "view_history.json")
        clone_history["daily_counts"].update(daily_counts(clones, "clones"))
        view_history["daily_counts"].update(daily_counts(views, "views"))

        all_time_clones = clone_history["baseline_total"] + sum(clone_history["daily_counts"].values())
        all_time_views = view_history["baseline_total"] + sum(view_history["daily_counts"].values())

        summary = {
            "views_14d": rolling_value(views, "count", "views"),
            "unique_visitors_14d": rolling_value(views, "uniques", "views"),
            "clones_14d": rolling_value(clones, "count", "clones"),
            "unique_cloners_14d": rolling_value(clones, "uniques", "clones"),
            "views_all_time_recorded": all_time_views,
            "clones_all_time_recorded": all_time_clones,
            "release_downloads_total": downloads["total_downloads"],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        write_json_atomic(ROOT / "views.json", views)
        write_json_atomic(ROOT / "clones.json", clones)
        write_json_atomic(ROOT / "view_history.json", view_history)
        write_json_atomic(ROOT / "clone_history.json", clone_history)
        write_json_atomic(ROOT / "all_time.json", {"all_time": all_time_clones})
        write_json_atomic(ROOT / "referrers.json", {"referrers": referrers, "updated_at": summary["updated_at"]})
        write_json_atomic(ROOT / "popular_paths.json", {"paths": popular_paths, "updated_at": summary["updated_at"]})
        write_json_atomic(ROOT / "release_downloads.json", downloads)
        write_json_atomic(ROOT / "traffic_summary.json", summary)

    except (RuntimeError, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Repository: {repo}")
    print(f"Views: {summary['views_14d']} ({summary['unique_visitors_14d']} unique visitors) in the 14-day window")
    print(f"Clones: {summary['clones_14d']} ({summary['unique_cloners_14d']} unique cloners) in the 14-day window")
    print(f"Release asset downloads: {downloads['total_downloads']}")
    print(f"Recorded cumulative views: {all_time_views}; clones: {all_time_clones}")
    print(f"Popular referrers: {len(referrers)}; popular paths: {len(popular_paths)}")
    print("Updated traffic, history, referrer, path, release-download, and summary JSON files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
