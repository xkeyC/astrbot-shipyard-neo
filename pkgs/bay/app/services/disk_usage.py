"""Latest disk measurement of each sandbox with a disk budget.

The disk_usage GC task writes a report per running sandbox every cycle;
``GET /v1/sandboxes/{id}/disk`` reads it, so a client (AstrBot) can tell the
agent on its next use that the sandbox is filling up or was recycled. Reports
live in this process only: after a restart they come back with the first GC
cycle, and a recycle notice the agent never fetched is lost.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from app.utils.size import format_size

DiskState = Literal["ok", "warning"]

# Recycling the containers has to free at least this share of the budget
# (1 GiB of 20 GiB); below it a full sandbox only gets the warning.
MIN_RECLAIM_FRACTION = 0.05


@dataclass(frozen=True)
class DiskUsageReport:
    sandbox_id: str
    limit_bytes: int
    workspace_bytes: int
    container_bytes: int
    warn_ratio: float
    measured_at: datetime
    #: The last time the disk budget made Bay destroy the sandbox's containers.
    #: Kept across later measurements, so the notice survives a restart of the
    #: sandbox that happens before anyone reads it.
    last_reclaimed_at: datetime | None = None
    #: Usage that triggered that recycle.
    reclaimed_used_bytes: int | None = None
    reclaimed_workspace_bytes: int | None = None
    #: False when the workspace could not be measured this cycle (counted as
    #: 0): then nothing is recycled, since whether that would help is unknown.
    workspace_measured: bool = True

    @property
    def used_bytes(self) -> int:
        return self.workspace_bytes + self.container_bytes

    @property
    def ratio(self) -> float:
        return self.used_bytes / self.limit_bytes

    @property
    def state(self) -> DiskState:
        return "warning" if self.ratio >= self.warn_ratio else "ok"

    @property
    def recyclable(self) -> bool:
        """Whether recycling the containers would free a real share of the budget."""
        return (
            self.workspace_measured
            and self.workspace_bytes < self.limit_bytes
            and self.container_bytes >= MIN_RECLAIM_FRACTION * self.limit_bytes
        )

    def warning(self) -> str | None:
        """What to tell the agent while usage is at or over the warn ratio.

        It promises a recycle only when one would really happen at the budget:
        while what the container wrote outside /workspace is below
        MIN_RECLAIM_FRACTION of it, a full sandbox only keeps this warning.
        """
        if self.state != "warning":
            return None
        limit = format_size(self.limit_bytes)
        head = (
            f"Sandbox disk usage is {format_size(self.used_bytes)} of {limit} "
            f"({self.ratio:.0%}): "
            + (
                f"{format_size(self.workspace_bytes)} in /workspace and "
                if self.workspace_measured
                else "/workspace (not measured this time) plus "
            )
            + f"{format_size(self.container_bytes)} outside it (packages added with "
            "nix shell or comma, caches, files written outside /workspace)."
        )
        if self.workspace_bytes >= self.limit_bytes:
            return (
                f"{head} /workspace alone is over the budget. Delete files you no longer "
                "need in /workspace now (check with `du -sh /workspace/* | sort -h`). "
                "Recycling the container would not bring it under the budget, so the "
                "sandbox keeps running, but do not write more until it is back under."
            )
        cleanup = (
            "Free space now: delete what you no longer need in /workspace and run "
            "`nix store gc` to drop packages fetched with nix shell or comma."
        )
        threshold = format_size(int(MIN_RECLAIM_FRACTION * self.limit_bytes))
        if self.container_bytes < MIN_RECLAIM_FRACTION * self.limit_bytes:
            return (
                f"{head} {cleanup} Most of it is in /workspace, which recycling the "
                "container would not free: past the budget the sandbox keeps running "
                f"but is recycled once more than {threshold} is written outside "
                "/workspace (running processes stop, everything outside /workspace is lost)."
            )
        return (
            f"{head} {cleanup} When usage reaches {limit} the sandbox container is "
            "recycled: running processes stop and everything outside /workspace is lost."
        )

    def reclaim_notice(self) -> str | None:
        """What to tell the agent after the disk budget recycled the container."""
        if self.last_reclaimed_at is None:
            return None
        used = self.reclaimed_used_bytes or 0
        workspace = self.reclaimed_workspace_bytes or 0
        limit = format_size(self.limit_bytes)
        notice = (
            f"The sandbox container was recycled at {_utc(self.last_reclaimed_at)} "
            f"because disk usage reached {format_size(used)} of {limit} "
            f"({format_size(workspace)} in /workspace, {format_size(max(used - workspace, 0))} "
            "outside it). Running processes were stopped and everything outside "
            "/workspace (packages added with nix shell or comma, caches) was reset; "
            "files in /workspace were kept."
        )
        if workspace >= self.warn_ratio * self.limit_bytes:
            notice += (
                f" /workspace alone takes {format_size(workspace)} "
                f"({workspace / self.limit_bytes:.0%} of {limit}): delete files you no "
                "longer need there, or the container will be recycled again."
            )
        return notice

    def reclaimed(self, at: datetime) -> DiskUsageReport:
        """This report, marked as having recycled the sandbox's containers."""
        return replace(
            self,
            # The containers and what they wrote are gone.
            container_bytes=0,
            last_reclaimed_at=at,
            reclaimed_used_bytes=self.used_bytes,
            reclaimed_workspace_bytes=self.workspace_bytes,
        )


def _utc(value: datetime) -> str:
    """Bay keeps naive UTC datetimes; say so in text meant for the agent."""
    return value.replace(tzinfo=UTC, microsecond=0).isoformat()


_reports: dict[str, DiskUsageReport] = {}


def get_report(sandbox_id: str) -> DiskUsageReport | None:
    return _reports.get(sandbox_id)


def record(report: DiskUsageReport) -> None:
    _reports[report.sandbox_id] = report


def forget(sandbox_id: str) -> None:
    _reports.pop(sandbox_id, None)


def sandbox_ids() -> list[str]:
    return list(_reports)


def clear() -> None:
    """Drop every report (tests)."""
    _reports.clear()
