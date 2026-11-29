"""DiskUsageGC: measure sandboxes against resources.disk, warn, recycle when full."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel

from app.config import DiskUsageGCConfig, ProfileConfig, ResourceSpec, Settings
from app.models.cargo import Cargo
from app.models.sandbox import Sandbox
from app.models.session import Session, SessionStatus
from app.services import disk_usage
from app.services.disk_usage import DiskUsageReport
from app.services.gc.tasks.disk_usage import DiskUsageGC
from app.utils.datetime import utcnow
from app.utils.size import format_size, parse_size
from tests.fakes import FakeDriver

GIB = 1024**3


class DiskFakeDriver(FakeDriver):
    def __init__(self) -> None:
        super().__init__()
        self.container_bytes: dict[str, int] = {}
        self.volume_bytes: dict[str, int] = {}

    async def container_disk_usage(self, container_id: str) -> int | None:
        return self.container_bytes.get(container_id)

    async def volume_disk_usage(self, name: str) -> int | None:
        return self.volume_bytes.get(name)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database={"url": "sqlite+aiosqlite:///:memory:"},
        profiles=[
            ProfileConfig(
                id="python-gpu",
                image="ship:latest",
                resources=ResourceSpec(cpus=4.0, memory="8g", disk="20g"),
            ),
            ProfileConfig(id="no-budget", image="ship:latest"),
        ],
    )


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def _clear_reports():
    disk_usage.clear()
    yield
    disk_usage.clear()


async def _running_sandbox(
    db: AsyncSession,
    sandbox_id: str,
    *,
    profile_id: str = "python-gpu",
    warm: bool = False,
) -> None:
    db.add(Cargo(id=f"cargo-{sandbox_id}", owner="o", driver_ref=f"vol-{sandbox_id}"))
    db.add(
        Session(
            id=f"sess-{sandbox_id}",
            sandbox_id=sandbox_id,
            profile_id=profile_id,
            container_id=f"ctr-{sandbox_id}",
            observed_state=SessionStatus.RUNNING,
            desired_state=SessionStatus.RUNNING,
        )
    )
    db.add(
        Sandbox(
            id=sandbox_id,
            owner="o",
            profile_id=profile_id,
            cargo_id=f"cargo-{sandbox_id}",
            current_session_id=f"sess-{sandbox_id}",
            idle_expires_at=utcnow() + timedelta(hours=1),
            is_warm_pool=warm,
        )
    )
    await db.commit()


async def _run(driver: DiskFakeDriver, db: AsyncSession, settings: Settings):
    with patch("app.services.gc.tasks.disk_usage.get_settings", return_value=settings):
        return await DiskUsageGC(driver, db, DiskUsageGCConfig(warn_ratio=0.7)).run()


async def test_below_warn_ratio_is_ok(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 5 * GIB
    driver.container_bytes["ctr-sb1"] = 3 * GIB

    result = await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert result.cleaned_count == 0
    assert report.used_bytes == 8 * GIB
    assert report.limit_bytes == 20 * GIB
    assert report.state == "ok"
    assert report.warning() is None
    assert report.reclaim_notice() is None


async def test_warns_at_seventy_percent(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 9 * GIB
    driver.container_bytes["ctr-sb1"] = 5 * GIB  # 14 GiB = 70 %

    result = await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert result.cleaned_count == 0
    assert report.state == "warning"
    warning = report.warning()
    assert "14.0 GiB of 20.0 GiB (70%)" in warning
    assert "nix store gc" in warning
    assert "When usage reaches 20.0 GiB" in warning  # 5 GiB outside: recyclable
    sandbox = await db.get(Sandbox, "sb1")
    assert sandbox.current_session_id == "sess-sb1"


async def test_full_budget_recycles_containers_and_keeps_notice(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    result = await _run(driver, db, settings)

    assert result.cleaned_count == 1
    assert "ctr-sb1" in driver.destroy_calls
    db.expire_all()
    sandbox = await db.get(Sandbox, "sb1")
    assert sandbox.current_session_id is None
    assert sandbox.idle_expires_at is None
    assert await db.get(Cargo, "cargo-sb1") is not None  # workspace kept

    report = disk_usage.get_report("sb1")
    assert report.last_reclaimed_at is not None
    notice = report.reclaim_notice()
    assert "recycled" in notice and "20.0 GiB of 20.0 GiB" in notice
    assert "/workspace alone" not in notice  # the workspace is small

    # Next cycle: no session any more, the notice stays for the client.
    await _run(driver, db, settings)
    assert disk_usage.get_report("sb1").reclaim_notice() == notice


async def test_reclaim_notice_survives_the_next_measurement(db, settings):
    driver = DiskFakeDriver()
    reclaimed_at = utcnow() - timedelta(minutes=3)
    disk_usage.record(
        DiskUsageReport(
            sandbox_id="sb1",
            limit_bytes=20 * GIB,
            workspace_bytes=15 * GIB,
            container_bytes=6 * GIB,
            warn_ratio=0.7,
            measured_at=reclaimed_at,
        ).reclaimed(reclaimed_at)
    )
    await _running_sandbox(db, "sb1")  # restarted on the agent's next use
    driver.volume_bytes["vol-sb1"] = 15 * GIB
    driver.container_bytes["ctr-sb1"] = 0

    await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert report.last_reclaimed_at == reclaimed_at
    assert report.state == "warning"  # 15 of 20 GiB, all in the workspace
    assert "/workspace alone takes 15.0 GiB (75% of 20.0 GiB)" in report.reclaim_notice()


async def test_skips_warm_pool_and_profiles_without_budget(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "warm", warm=True)
    await _running_sandbox(db, "free", profile_id="no-budget")
    driver.container_bytes["ctr-warm"] = 30 * GIB
    driver.container_bytes["ctr-free"] = 30 * GIB

    result = await _run(driver, db, settings)

    assert result.cleaned_count == 0
    assert driver.destroy_calls == []
    assert disk_usage.get_report("warm") is None
    assert disk_usage.get_report("free") is None


async def test_driver_that_measures_nothing_leaves_it_unmeasured(db, settings):
    driver = DiskFakeDriver()  # knows no sizes at all (e.g. the k8s driver)
    await _running_sandbox(db, "sb1")

    result = await _run(driver, db, settings)

    assert result.errors == []
    assert disk_usage.get_report("sb1") is None


async def test_missing_part_counts_as_zero(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.container_bytes["ctr-sb1"] = 2 * GIB  # workspace not measurable

    await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert (report.workspace_bytes, report.container_bytes) == (0, 2 * GIB)


async def test_workspace_alone_over_budget_warns_but_never_recycles(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 21 * GIB
    driver.container_bytes["ctr-sb1"] = 1 * GIB

    result = await _run(driver, db, settings)

    assert result.cleaned_count == 0
    assert driver.destroy_calls == []
    report = disk_usage.get_report("sb1")
    assert report.last_reclaimed_at is None
    assert report.state == "warning"
    assert "/workspace alone is over the budget" in report.warning()
    assert "would not bring it under" in report.warning()


async def test_stopped_sandbox_report_drops_the_container_part(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 6 * GIB
    driver.container_bytes["ctr-sb1"] = 9 * GIB
    await _run(driver, db, settings)
    assert disk_usage.get_report("sb1").state == "warning"

    sandbox = await db.get(Sandbox, "sb1")
    sandbox.current_session_id = None  # idle GC reclaimed it
    await db.commit()
    await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert report.container_bytes == 0
    assert report.workspace_bytes == 6 * GIB
    assert report.state == "ok"


async def test_forgets_deleted_sandboxes(db, settings):
    driver = DiskFakeDriver()
    disk_usage.record(
        DiskUsageReport(
            sandbox_id="gone",
            limit_bytes=20 * GIB,
            workspace_bytes=0,
            container_bytes=0,
            warn_ratio=0.7,
            measured_at=utcnow(),
        )
    )
    db.add(Sandbox(id="gone", owner="o", deleted_at=utcnow()))
    await db.commit()

    await _run(driver, db, settings)

    assert disk_usage.get_report("gone") is None


def test_parse_and_format_sizes():
    assert parse_size("20g") == 20 * GIB
    assert parse_size("20GiB") == 20 * GIB
    assert parse_size("512M") == 512 * 1024**2
    assert parse_size("1024") == 1024
    with pytest.raises(ValueError):
        parse_size("lots")
    assert format_size(int(15.25 * GIB)) == "15.2 GiB"
    assert format_size(830 * 1024**2) == "830 MiB"


def test_docker_tree_bytes_counts_hard_links_once(tmp_path: Path):
    from app.drivers.docker.docker import _tree_bytes

    (tmp_path / "sub").mkdir()
    data = tmp_path / "sub" / "a.bin"
    data.write_bytes(b"x" * 1_000_000)
    (tmp_path / "b.bin").hardlink_to(data)
    single, _ = _tree_bytes(tmp_path / "sub")
    both, unreadable = _tree_bytes(tmp_path)
    assert unreadable == 0
    assert single >= 1_000_000
    assert both - single < 64 * 1024  # only the extra directory entry


async def test_disk_endpoint_reports_state_and_messages():
    from unittest.mock import AsyncMock, MagicMock

    from app.api.v1.sandboxes import get_disk_usage

    mgr = MagicMock()
    mgr.get = AsyncMock(return_value=MagicMock(id="sb1"))

    empty = await get_disk_usage("sb1", mgr, "o")
    assert empty.state == "unmeasured"
    assert empty.warning is None and empty.reclaim_notice is None

    measured_at = utcnow()
    disk_usage.record(
        DiskUsageReport(
            sandbox_id="sb1",
            limit_bytes=20 * GIB,
            workspace_bytes=10 * GIB,
            container_bytes=5 * GIB,
            warn_ratio=0.7,
            measured_at=measured_at,
        )
    )
    response = await get_disk_usage("sb1", mgr, "o")
    assert response.state == "warning"
    assert response.used_bytes == 15 * GIB
    assert response.ratio == 0.75
    assert response.measured_at == measured_at
    assert response.warning and response.reclaim_notice is None


async def test_small_container_part_never_triggers_a_recycle(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = int(19.8 * GIB)  # just under the budget
    driver.container_bytes["ctr-sb1"] = 300 * 1024**2  # a fresh container's baseline

    result = await _run(driver, db, settings)

    assert result.cleaned_count == 0
    assert driver.destroy_calls == []
    report = disk_usage.get_report("sb1")
    assert report.state == "warning"
    # It says what really happens: no recycle now, clean the workspace.
    assert "recycling the container would not free" in report.warning()
    assert "When usage reaches" not in report.warning()


async def test_measurement_error_keeps_the_previous_report(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 6 * GIB
    driver.container_bytes["ctr-sb1"] = 9 * GIB
    await _run(driver, db, settings)

    async def broken(container_id):
        raise RuntimeError("docker hiccup")

    driver.container_disk_usage = broken
    result = await _run(driver, db, settings)

    assert result.errors
    report = disk_usage.get_report("sb1")
    assert report.container_bytes == 9 * GIB  # not zeroed as if stopped
    assert report.state == "warning"


def test_reclaim_notice_states_utc():
    at = utcnow()
    report = DiskUsageReport(
        sandbox_id="sb1",
        limit_bytes=20 * GIB,
        workspace_bytes=0,
        container_bytes=21 * GIB,
        warn_ratio=0.7,
        measured_at=at,
    ).reclaimed(at)
    assert "+00:00" in report.reclaim_notice()


async def test_bind_cargo_is_measured_under_the_cargo_root(tmp_path):
    """Bay in a container: the host path exists only as an empty directory."""
    from unittest.mock import MagicMock, patch

    from app.drivers.docker.docker import DockerDriver

    host_path = tmp_path / "host" / "bay-cargo-ws-1"
    host_path.mkdir(parents=True)  # what create_volume leaves inside Bay
    root = tmp_path / "cargos"
    (root / "bay-cargo-ws-1").mkdir(parents=True)
    (root / "bay-cargo-ws-1" / "data.bin").write_bytes(b"x" * 2_000_000)
    settings = MagicMock()
    settings.cargo.root_path = str(root)
    driver = DockerDriver.__new__(DockerDriver)
    with patch("app.drivers.docker.docker.get_settings", return_value=settings):
        size = await driver.volume_disk_usage(str(host_path))
    assert size >= 2_000_000


async def test_recycled_report_drops_the_container_part(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    await _run(driver, db, settings)

    report = disk_usage.get_report("sb1")
    assert report.container_bytes == 0
    assert report.state == "ok"  # 4 of 20 GiB left
    assert report.warning() is None
    assert report.reclaim_notice()


async def test_failed_destroy_withdraws_the_recycle(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    from app.drivers.base import ContainerInfo, ContainerStatus

    async def broken_destroy(container_id):
        raise RuntimeError("docker timeout")

    async def still_there(container_id, *, runtime_port=None):
        return ContainerInfo(container_id=container_id, status=ContainerStatus.RUNNING)

    driver.destroy = broken_destroy
    driver.status = still_there
    result = await _run(driver, db, settings)

    assert result.cleaned_count == 0
    report = disk_usage.get_report("sb1")
    assert report.last_reclaimed_at is None  # nothing to announce
    assert report.container_bytes == 16 * GIB
    db.expire_all()
    sandbox = await db.get(Sandbox, "sb1")
    assert sandbox.current_session_id == "sess-sb1"  # measured again next cycle


async def test_reclaim_error_withdraws_the_recycle(db, settings):
    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB
    task = DiskUsageGC(driver, db, DiskUsageGCConfig(warn_ratio=0.7))

    async def broken_reclaim(sandbox_id, session_id, report):
        raise RuntimeError("db error")

    task._reclaim = broken_reclaim
    with patch("app.services.gc.tasks.disk_usage.get_settings", return_value=settings):
        result = await task.run()

    assert result.errors
    assert disk_usage.get_report("sb1").last_reclaimed_at is None


async def test_destroy_error_after_the_container_is_gone_counts_as_recycled(db, settings):
    from app.drivers.base import ContainerInfo, ContainerStatus

    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    async def destroy_then_fail(container_id):
        raise RuntimeError("timeout after removal")

    async def gone(container_id, *, runtime_port=None):
        return ContainerInfo(container_id=container_id, status=ContainerStatus.NOT_FOUND)

    driver.destroy = destroy_then_fail
    driver.status = gone
    result = await _run(driver, db, settings)

    assert result.cleaned_count == 1
    assert disk_usage.get_report("sb1").reclaim_notice()


async def test_unmeasurable_sandbox_keeps_an_unread_recycle_notice(db, settings):
    at = utcnow()
    disk_usage.record(
        DiskUsageReport(
            sandbox_id="sb1",
            limit_bytes=20 * GIB,
            workspace_bytes=4 * GIB,
            container_bytes=16 * GIB,
            warn_ratio=0.7,
            measured_at=at,
        ).reclaimed(at)
    )
    driver = DiskFakeDriver()  # measures nothing now
    await _running_sandbox(db, "sb1")

    await _run(driver, db, settings)

    assert disk_usage.get_report("sb1").reclaim_notice()


async def test_db_error_after_the_containers_went_keeps_the_notice(db, settings):
    """The processes are gone: the agent is told even if bookkeeping failed."""
    from app.drivers.base import ContainerInfo, ContainerStatus

    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    async def gone(container_id, *, runtime_port=None):
        return ContainerInfo(container_id=container_id, status=ContainerStatus.NOT_FOUND)

    driver.status = gone
    task = DiskUsageGC(driver, db, DiskUsageGCConfig(warn_ratio=0.7))
    real_destroy = task._session_mgr.destroy

    async def destroy_then_db_error(session):
        await real_destroy(session)
        raise RuntimeError("database is locked")

    task._session_mgr.destroy = destroy_then_db_error
    with patch("app.services.gc.tasks.disk_usage.get_settings", return_value=settings):
        result = await task.run()

    assert result.cleaned_count == 1
    assert disk_usage.get_report("sb1").reclaim_notice()
    db.expire_all()
    assert (await db.get(Sandbox, "sb1")).current_session_id is None


async def test_commit_failure_after_a_failed_destroy_still_clears_the_session(db, settings):
    """The fallback reads no expired ORM object and finishes in a new transaction."""
    from app.drivers.base import ContainerInfo, ContainerStatus

    driver = DiskFakeDriver()
    await _running_sandbox(db, "sb1")
    driver.volume_bytes["vol-sb1"] = 4 * GIB
    driver.container_bytes["ctr-sb1"] = 16 * GIB

    async def destroy_fails(container_id):
        raise RuntimeError("timeout")

    async def gone(container_id, *, runtime_port=None):
        return ContainerInfo(container_id=container_id, status=ContainerStatus.NOT_FOUND)

    driver.destroy = destroy_fails
    driver.status = gone
    task = DiskUsageGC(driver, db, DiskUsageGCConfig(warn_ratio=0.7))
    real_commit = db.commit
    calls = {"n": 0}

    async def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database is locked")
        await real_commit()

    db.commit = flaky_commit
    with patch("app.services.gc.tasks.disk_usage.get_settings", return_value=settings):
        result = await task.run()
    db.commit = real_commit

    assert result.errors == []
    assert result.cleaned_count == 1
    assert disk_usage.get_report("sb1").reclaim_notice()
    db.expire_all()
    assert (await db.get(Sandbox, "sb1")).current_session_id is None


def test_unmeasured_workspace_is_not_recycled_nor_shown_as_zero():
    report = DiskUsageReport(
        sandbox_id="sb1",
        limit_bytes=20 * GIB,
        workspace_bytes=0,
        container_bytes=21 * GIB,
        warn_ratio=0.7,
        measured_at=utcnow(),
        workspace_measured=False,
    )
    assert not report.recyclable
    over = DiskUsageReport(
        sandbox_id="sb1",
        limit_bytes=20 * GIB,
        workspace_bytes=0,
        container_bytes=15 * GIB,
        warn_ratio=0.7,
        measured_at=utcnow(),
        workspace_measured=False,
    )
    assert "not measured" in over.warning()
    assert "0 B in /workspace" not in over.warning()
