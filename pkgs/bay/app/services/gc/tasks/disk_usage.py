"""DiskUsageGC - measure sandboxes against their disk budget, recycle full ones."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.concurrency.locks import get_sandbox_lock
from app.config import DiskUsageGCConfig, get_settings
from app.drivers.base import ContainerStatus
from app.managers.session import SessionManager
from app.models.cargo import Cargo
from app.models.sandbox import Sandbox
from app.models.session import Session
from app.services import disk_usage
from app.services.disk_usage import DiskUsageReport
from app.services.gc.base import GCResult, GCTask
from app.utils.datetime import utcnow

if TYPE_CHECKING:
    from app.drivers.base import Driver

logger = structlog.get_logger()


def _forget_measurement(sandbox_id: str) -> None:
    """Drop a sandbox's measurement, but not a recycle notice nobody read yet."""
    report = disk_usage.get_report(sandbox_id)
    if report is None:
        return
    if report.last_reclaimed_at is None:
        disk_usage.forget(sandbox_id)
    else:
        disk_usage.record(replace(report, container_bytes=0))


class DiskUsageGC(GCTask):
    """GC task enforcing ``resources.disk`` of a sandbox's profile.

    Scope:
        sandboxes with a current session (running containers), not warm-pool
        instances, whose profile's primary container has ``resources.disk``.

    Measure:
        the cargo (workspace) plus the writable layer of every container of
        the current session; the result goes to app.services.disk_usage.

    Action at the full budget:
        destroy the sandbox's sessions as IdleSessionGC does. That frees what
        the containers wrote outside the workspace; the workspace stays, and
        the next use starts a fresh container.
    """

    def __init__(
        self,
        driver: "Driver",
        db_session: AsyncSession,
        config: DiskUsageGCConfig | None = None,
    ) -> None:
        self._driver = driver
        self._db = db_session
        self._config = config or DiskUsageGCConfig()
        self._log = logger.bind(gc_task="disk_usage")
        self._session_mgr = SessionManager(driver, db_session)

    @property
    def name(self) -> str:
        return "disk_usage"

    async def run(self) -> GCResult:
        result = GCResult(task_name=self.name)
        settings = get_settings()

        # Fresh transaction, as in IdleSessionGC.
        await self._db.rollback()
        rows = (
            await self._db.execute(
                select(Sandbox, Session)
                .join(Session, Session.id == Sandbox.current_session_id)
                .where(
                    Sandbox.deleted_at.is_(None),
                    Sandbox.is_warm_pool.is_(False),
                )
            )
        ).all()
        # Plain values: the ORM objects detach once a reclaim rolls back.
        targets = []
        for sandbox, session in rows:
            container_ids = [
                c["container_id"] for c in session.containers or [] if c.get("container_id")
            ] or ([session.container_id] if session.container_id else [])
            targets.append(
                (sandbox.id, sandbox.profile_id, sandbox.cargo_id, session.id, container_ids)
            )

        # Sandboxes with running containers this cycle (measured or not):
        # _drop_deleted must not take them for stopped ones.
        running: set[str] = set()
        for sandbox_id, profile_id, cargo_id, session_id, container_ids in targets:
            profile = settings.get_profile(profile_id)
            primary = profile.get_primary_container() if profile else None
            limit = primary.resources.disk_bytes if primary else None
            if not limit:
                _forget_measurement(sandbox_id)
                result.skipped_count += 1
                continue
            running.add(sandbox_id)
            try:
                report = await self._measure(sandbox_id, cargo_id, container_ids, limit)
                if report is None:  # the driver cannot measure this sandbox
                    _forget_measurement(sandbox_id)
                    result.skipped_count += 1
                    continue
                # Recycling frees only what the containers wrote. It must free
                # a real share of the budget: a fresh container writes a little
                # at start, and recycling for that (or when the workspace alone
                # is over the budget) would only kill the agent's processes
                # again every cycle. Otherwise the warning has to do.
                disk_usage.record(report)
                if report.used_bytes >= limit and report.recyclable:
                    recycled = await self._reclaim(sandbox_id, session_id, container_ids, report)
                    if recycled is not None:
                        report = recycled
                        result.cleaned_count += 1
                    else:
                        result.skipped_count += 1
                else:
                    result.skipped_count += 1
                disk_usage.record(report)
            except Exception as e:
                self._log.exception("gc.disk_usage.item_error", sandbox_id=sandbox_id, error=str(e))
                result.add_error(f"sandbox {sandbox_id}: {e}")
                try:  # a failed reclaim may leave the session unusable
                    await self._db.rollback()
                except Exception:
                    pass

        await self._drop_deleted(running)
        return result

    async def _measure(
        self,
        sandbox_id: str,
        cargo_id: str | None,
        container_ids: list[str],
        limit: int,
    ) -> DiskUsageReport | None:
        """Measure one sandbox; None when the driver could measure nothing."""
        container_sizes = [
            await self._driver.container_disk_usage(container_id) for container_id in container_ids
        ]
        workspace_size = None
        cargo = await self._db.get(Cargo, cargo_id) if cargo_id else None
        if cargo is not None and cargo.driver_ref:
            workspace_size = await self._driver.volume_disk_usage(cargo.driver_ref)
        if workspace_size is None and all(size is None for size in container_sizes):
            return None
        if workspace_size is None:
            self._log.warning(
                "gc.disk_usage.workspace_unmeasured",
                sandbox_id=sandbox_id,
                cargo_ref=cargo.driver_ref if cargo else None,
            )
        container_bytes = sum(size or 0 for size in container_sizes)
        workspace_bytes = workspace_size or 0

        previous = disk_usage.get_report(sandbox_id)
        report = DiskUsageReport(
            sandbox_id=sandbox_id,
            limit_bytes=limit,
            workspace_bytes=workspace_bytes,
            container_bytes=container_bytes,
            warn_ratio=self._config.warn_ratio,
            measured_at=utcnow(),
            last_reclaimed_at=previous.last_reclaimed_at if previous else None,
            reclaimed_used_bytes=previous.reclaimed_used_bytes if previous else None,
            reclaimed_workspace_bytes=previous.reclaimed_workspace_bytes if previous else None,
            workspace_measured=workspace_size is not None,
        )
        self._log.info(
            "gc.disk_usage.measured",
            sandbox_id=sandbox_id,
            used_bytes=report.used_bytes,
            workspace_bytes=workspace_bytes,
            container_bytes=container_bytes,
            limit_bytes=limit,
            state=report.state,
        )
        return report

    async def _reclaim(
        self,
        sandbox_id: str,
        session_id: str,
        container_ids: list[str],
        report: DiskUsageReport,
    ) -> DiskUsageReport | None:
        """Destroy the sandbox's sessions; the recycled report, or None.

        The recycle mark is recorded once the sandbox is locked and still on
        the measured session, before the containers go: a tool call they cut
        short can already find the notice. Whether it stays depends on what
        happened to that session's containers, not on bookkeeping errors: gone
        means the agent's processes and files outside /workspace are gone, so
        it is told; still there means nothing was recycled (retried next cycle).
        """
        # End the open transaction before queueing on the lock: it holds a pooled
        # DB connection, and a burst of waiters exhausted the pool so the request
        # holding the lock could not commit (sessions stuck STARTING).
        await self._db.rollback()
        lock = await get_sandbox_lock(sandbox_id)
        async with lock:
            await self._db.rollback()
            sandbox = (
                (
                    await self._db.execute(
                        select(Sandbox).where(Sandbox.id == sandbox_id).with_for_update()
                    )
                )
                .scalars()
                .first()
            )
            if (
                sandbox is None
                or sandbox.deleted_at is not None
                or sandbox.current_session_id != session_id
            ):
                await self._db.rollback()  # release the row lock right away
                return None

            self._log.warning("gc.disk_usage.reclaiming", sandbox_id=sandbox_id)
            recycled = report.reclaimed(utcnow())
            disk_usage.record(recycled)
            # Plain values: after a rollback the ORM objects are expired, and
            # reading them in an AsyncSession would raise (MissingGreenlet).
            try:
                sessions = (
                    (
                        await self._db.execute(
                            select(Session).where(Session.sandbox_id == sandbox_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                current_gone = True
                for session, sid in [(s, s.id) for s in sessions]:
                    is_current = sid == session_id
                    try:
                        await self._session_mgr.destroy(session)
                    except Exception as e:
                        self._log.warning(
                            "gc.disk_usage.session_destroy_error",
                            session_id=session_id if is_current else "other",
                            error=str(e),
                        )
                        # A forced delete can fail after the container is gone
                        # (timeouts on a large layer): then it did its job.
                        if is_current and not await self._containers_gone(container_ids):
                            current_gone = False
                if current_gone:
                    sandbox.current_session_id = None
                    sandbox.idle_expires_at = None
                await self._db.commit()
                if current_gone:
                    return recycled
            except Exception as e:
                self._log.warning(
                    "gc.disk_usage.reclaim_error", sandbox_id=sandbox_id, error=str(e)
                )
                try:
                    await self._db.rollback()
                except Exception:
                    pass
                if await self._containers_gone(container_ids):
                    await self._clear_current_session(sandbox_id, session_id)
                    return recycled
            disk_usage.record(report)  # nothing was recycled after all
            return None

    async def _clear_current_session(self, sandbox_id: str, session_id: str) -> None:
        """Best effort, in a fresh transaction after a failed one."""
        try:
            sandbox = await self._db.get(Sandbox, sandbox_id)
            if sandbox is not None and sandbox.current_session_id == session_id:
                sandbox.current_session_id = None
                sandbox.idle_expires_at = None
                await self._db.commit()
        except Exception as e:
            self._log.warning(
                "gc.disk_usage.clear_session_error", sandbox_id=sandbox_id, error=str(e)
            )
            try:
                await self._db.rollback()
            except Exception:
                pass

    async def _containers_gone(self, container_ids: list[str]) -> bool:
        """Whether the measured session's containers no longer run.

        Removed, being removed or exited all mean the agent's processes are
        gone. A status call that fails is retried once (Docker can be slow
        while it deletes a large layer); still failing counts as running.
        """
        for container_id in container_ids:
            for attempt in range(2):
                try:
                    info = await self._driver.status(container_id)
                    break
                except Exception:
                    if attempt:
                        return False
                    await asyncio.sleep(2)
            if info.status not in (
                ContainerStatus.NOT_FOUND,
                ContainerStatus.REMOVING,
                ContainerStatus.EXITED,
            ):
                return False
        return True

    async def _drop_deleted(self, running: set[str]) -> None:
        """Forget reports of deleted sandboxes; zero the container part of
        sandboxes that have no containers now.

        A sandbox without a session keeps its report: it may carry a recycle
        notice nobody has read yet.
        """
        stale = [sid for sid in disk_usage.sandbox_ids() if sid not in running]
        if not stale:
            return
        alive = set(
            (
                await self._db.execute(
                    select(Sandbox.id).where(Sandbox.id.in_(stale), Sandbox.deleted_at.is_(None))
                )
            )
            .scalars()
            .all()
        )
        for sandbox_id in stale:
            if sandbox_id not in alive:
                disk_usage.forget(sandbox_id)
                continue
            # No containers any more: what they wrote is gone with them, so the
            # next container starts from the workspace alone.
            report = disk_usage.get_report(sandbox_id)
            if report is not None and report.container_bytes:
                disk_usage.record(replace(report, container_bytes=0))
