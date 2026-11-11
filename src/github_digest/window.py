"""The time window a digest covers, and the marker that remembers the last run."""

import json
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_FIRST_RUN = timedelta(days=3)

DURATION = re.compile(r"^([1-9]\d*)([dh])$")


def parse_since(value: str, now: datetime) -> datetime:
    """Turn a --since value (3d, 36h or YYYY-MM-DD) into a tz-aware datetime.

    A bare date means local midnight, since that's what someone typing a date
    means. A moment after `now` is rejected: it can only be a typo, and it would
    otherwise just produce an empty digest.
    """
    m = DURATION.match(value)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return now - (timedelta(days=n) if unit == "d" else timedelta(hours=n))
    try:
        day = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError(
            f"expected a duration like 3d or 36h, or a date like 2026-11-08: {value!r}"
        ) from None
    when = day.astimezone()
    if when > now:
        raise ValueError(f"date is in the future: {value}")
    return when


def window_start(
    since: datetime | None, marker: datetime | None, now: datetime
) -> datetime:
    """An explicit --since wins, then the last run, then a few days back."""
    if since is not None:
        return since
    if marker is not None:
        # The marker is the newest star already covered, and the window is
        # inclusive; starting just after it keeps that star out. GitHub's
        # timestamps are whole seconds, so nothing newer is lost.
        return marker + timedelta(microseconds=1)
    return now - DEFAULT_FIRST_RUN


def lookback_start(start: datetime, now: datetime, costar_days: int) -> datetime:
    """How far back to fetch stars so co-stars outside the window still count."""
    return min(start, now - timedelta(days=costar_days))


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "github-digest" / "state.json"


def read_marker(path: Path) -> datetime | None:
    """The newest star covered by the last run, or None if there's no usable one."""
    try:
        data = json.loads(path.read_text())
        return datetime.fromisoformat(data["last_star"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_marker(path: Path, when: datetime) -> None:
    # Atomic, so an interrupted write can't leave a corrupt marker behind
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump({"last_star": when.isoformat()}, f)
    os.replace(f.name, path)
