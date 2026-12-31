"""Built-in long-running scheduler (`hoyo-assistant daemon`) for NAS / VPS hosts."""

from __future__ import annotations

import asyncio
import datetime as dt
import random

from .core import http, log, t
from .runner import executor


def _parse_field(spec: str, lo: int, hi: int) -> set[int]:
    """Parse one cron field supporting *, */n, ranges and comma lists."""
    values: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if part == "*":
            values.update(range(lo, hi + 1))
        elif part.startswith("*/"):
            step = int(part[2:])
            if step <= 0:
                raise ValueError(f"Invalid cron step: {part}")
            values.update(range(lo, hi + 1, step))
        elif "-" in part:
            a_s, b_s = part.split("-", 1)
            a, b = int(a_s), int(b_s)
            if not (lo <= a <= b <= hi):
                raise ValueError(f"Cron range out of bounds: {part}")
            values.update(range(a, b + 1))
        else:
            n = int(part)
            if not (lo <= n <= hi):
                raise ValueError(f"Cron value out of bounds: {part}")
            values.add(n)
    if not values:
        raise ValueError(f"Empty cron field: {spec}")
    return values


def validate_cron(expr: str) -> None:
    """Raise ``ValueError`` if ``expr`` is not a valid 5-field cron string."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have 5 fields: {expr}")
    bounds = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    for field, (lo, hi) in zip(fields, bounds, strict=True):
        _parse_field(field, lo, hi)


def seconds_until_next_cron(expr: str, now: dt.datetime | None = None) -> float:
    """Compute seconds from ``now`` until the next cron match (minute precision)."""
    fields = expr.split()
    mins = _parse_field(fields[0], 0, 59)
    hours = _parse_field(fields[1], 0, 23)
    doms = _parse_field(fields[2], 1, 31)
    months = _parse_field(fields[3], 1, 12)
    dows = _parse_field(fields[4], 0, 6)  # Python weekday: 0=Mon .. 6=Sun

    cur = (now or dt.datetime.now()).replace(second=0, microsecond=0)
    for delta_min in range(1, 8 * 24 * 60 + 1):
        cand = cur + dt.timedelta(minutes=delta_min)
        if (
            cand.minute in mins
            and cand.hour in hours
            and cand.day in doms
            and cand.month in months
            and cand.weekday() in dows
        ):
            nxt = cand.replace(second=0, microsecond=0)
            return max((nxt - (now or dt.datetime.now())).total_seconds(), 0.0)
    raise ValueError(f"Could not find next cron occurrence: {expr}")


async def run_daemon(
    config_path: str | None = None,
    *,
    interval: int | None = None,
    cron: str | None = None,
    run_now: bool = True,
    jitter: int = 60,
    account_filter: list[str] | None = None,
) -> int:
    """Loop forever running tasks on schedule until cancelled (Ctrl+C / SIGTERM)."""
    if interval is not None and interval <= 0:
        raise ValueError("daemon interval must be positive seconds")
    if cron:
        validate_cron(cron)

    log.info(t("daemon.started", interval=interval, cron=cron or "-"))
    first = run_now
    while True:
        if first:
            first = False
        else:
            if cron:
                wait_s = seconds_until_next_cron(cron)
            else:
                assert interval is not None
                wait_s = float(interval)
            # Add small positive jitter so multiple hosts don't hit at :00 sharp
            if jitter > 0:
                wait_s += random.uniform(0, min(jitter, wait_s * 0.05))
            next_dt = dt.datetime.now() + dt.timedelta(seconds=wait_s)
            log.info(
                t(
                    "daemon.next_run",
                    time=next_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    seconds=int(wait_s),
                )
            )
            try:
                await asyncio.sleep(wait_s)
            except asyncio.CancelledError:
                raise

        log.info(t("daemon.run_start"))
        async with http:
            code, msg, _ = await executor.run_accounts(
                config_path=config_path,
                account_filter=account_filter,
                force_reload=True,
            )
        log.info(t("daemon.run_done", code=code, message=msg))
