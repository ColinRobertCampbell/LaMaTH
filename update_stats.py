#!/usr/bin/env python3
"""Update LaMaTH's rolling GitHub clone statistics and cumulative clone total.

GitHub exposes only the most recent 14 days of clone details. This script
stores one count per UTC date in clone_history.json so the overlapping
14-day window is never added repeatedly.

Environment:
    TRAFFIC_TOKEN       Fine-grained PAT with Administration: read access
                        to the repository.
    GITHUB_REPOSITORY   Optional owner/repository override (set by Actions).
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
from urllib.request import Request, urlopen

DEFAULT_REPO = "ColinRobertCampbell/LaMaTH"
API_VERSION = "2026-03-10"
ROOT = Path(__file__).resolve().parent
CLONES_FILE = ROOT / "clones.json"
ALL_TIME_FILE = ROOT / "all_time.json"
HISTORY_FILE = ROOT / "clone_history.json"


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read valid JSON from {path.name}: {exc}") from exc


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON beside the target, then atomically replace the target."""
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


def fetch_clone_stats(repo: str, token: str) -> dict[str, Any]:
    url = f"https://api.github.com/repos/{repo}/traffic/clones?per=day"
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "LaMaTH-clone-tracker",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 403:
            detail = (
                "GitHub denied access. The token needs repository "
                "Administration: read permission and must belong to an account "
                "with access to this repository."
            )
        else:
            detail = f"GitHub API returned HTTP {exc.code}: {body}"
        raise RuntimeError(detail) from exc
    except URLError as exc:
        raise RuntimeError(f"Could not contact GitHub API: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Could not read GitHub clone statistics: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("clones"), list):
        raise RuntimeError("GitHub returned an unexpected clone-statistics response.")
    return payload


def daily_counts_from_response(payload: dict[str, Any]) -> dict[str, int]:
    """Return {YYYY-MM-DD: clone_count} from GitHub's daily breakdown."""
    daily: dict[str, int] = {}
    for row in payload["clones"]:
        if not isinstance(row, dict) or "timestamp" not in row:
            raise RuntimeError("GitHub returned a malformed daily clone record.")
        timestamp = str(row["timestamp"])
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RuntimeError(f"Invalid clone timestamp from GitHub: {timestamp}") from exc
        if parsed.tzinfo is None:
            raise RuntimeError(f"Clone timestamp has no timezone: {timestamp}")
        day = parsed.astimezone(timezone.utc).date().isoformat()
        count = row.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RuntimeError(f"Invalid clone count for {day}: {count!r}")
        daily[day] = count
    return daily


def load_history(existing_all_time: Any) -> dict[str, Any]:
    history = read_json(HISTORY_FILE, None)
    if history is None:
        if not isinstance(existing_all_time, dict):
            raise RuntimeError("all_time.json must contain a JSON object.")
        baseline = existing_all_time.get("all_time", 0)
        if isinstance(baseline, bool) or not isinstance(baseline, int) or baseline < 0:
            raise RuntimeError("all_time.json must contain a non-negative integer 'all_time'.")
        return {"version": 1, "baseline_total": baseline, "daily_counts": {}}

    if not isinstance(history, dict) or history.get("version") != 1:
        raise RuntimeError("clone_history.json has an unsupported or invalid format.")
    baseline = history.get("baseline_total")
    daily = history.get("daily_counts")
    if isinstance(baseline, bool) or not isinstance(baseline, int) or baseline < 0:
        raise RuntimeError("clone_history.json has an invalid baseline_total.")
    if not isinstance(daily, dict):
        raise RuntimeError("clone_history.json has an invalid daily_counts object.")
    for day, count in daily.items():
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid date in clone_history.json: {day!r}") from exc
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise RuntimeError(f"Invalid historical clone count for {day}: {count!r}")
    return history


def update_tracker(payload: dict[str, Any]) -> tuple[int, int, int]:
    old_all_time = read_json(ALL_TIME_FILE, {"all_time": 0})
    history = load_history(old_all_time)

    # Replace recent dates with GitHub's latest values; retries are idempotent.
    history["daily_counts"].update(daily_counts_from_response(payload))

    baseline = history["baseline_total"]
    all_time = baseline + sum(history["daily_counts"].values())
    rolling_14d = payload.get("count", sum(row["count"] for row in payload["clones"]))
    if isinstance(rolling_14d, bool) or not isinstance(rolling_14d, int) or rolling_14d < 0:
        raise RuntimeError(f"Invalid 14-day clone total from GitHub: {rolling_14d!r}")

    write_json_atomic(CLONES_FILE, payload)
    write_json_atomic(HISTORY_FILE, history)
    write_json_atomic(ALL_TIME_FILE, {"all_time": all_time})

    return rolling_14d, all_time, len(history["daily_counts"])


def main() -> int:
    token = os.environ.get("TRAFFIC_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Error: set TRAFFIC_TOKEN before running this script.", file=sys.stderr)
        return 1

    repo = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO).strip()
    if repo.count("/") != 1 or any(part in ("", ".", "..") for part in repo.split("/")):
        print(f"Error: invalid repository name: {repo!r}", file=sys.stderr)
        return 1

    try:
        payload = fetch_clone_stats(repo, token)
        rolling_14d, all_time, days_tracked = update_tracker(payload)
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Repository: {repo}")
    print(f"Clones in GitHub's current 14-day window: {rolling_14d}")
    print(f"Cumulative clones recorded: {all_time}")
    print(f"Daily records retained: {days_tracked}")
    print("Updated clones.json, clone_history.json, and all_time.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
