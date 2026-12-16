"""Sessions must not stay STARTING after a start that did not finish.

Production incident (2026-12-15): a burst of uploads to a sandbox without a
running session queued on the sandbox lock, each holding a pooled DB
connection. The request starting the container could not get a connection
for its final commit (QueuePool timeout), its error handler then failed on an
expired ORM object, and the session row stayed STARTING with a healthy
container: every later request got "Session is starting" until an operator
stopped the sandbox.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel, select

from app.concurrency.locks import get_sandbox_lock
from app.config import ProfileConfig, ResourceSpec, Settings
from app.errors import SessionNotReadyError
from app.managers.sandbox import SandboxManager
from app.managers.session import SessionManager
from app.managers.session import session as session_module
from app.models.cargo import Cargo
from app.models.sandbox import Sandbox
from app.models.session import Session, SessionStatus
from app.utils.datetime import utcnow
from tests.fakes import FakeDriver


@pytest.fixture
def fake_settings() -> Settings:
    return Settings(
        database={"url": "sqlite+aiosqlite:///:memory:"},
        driver={"type": "docker"},
        profiles=[
            ProfileConfig(
                id="python-gpu",
                image="ship:latest",
                resources=ResourceSpec(cpus=1.0, memory="1g"),
                capabilities=["filesystem", "shell", "python"],
                idle_timeout=1800,
                runtime_port=8123,
            ),
        ],
    )


@pytest.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def profile(fake_settings: Settings) -> ProfileConfig:
    profile = fake_settings.get_profile("python-gpu")
    assert profile is not None
    return profile


@pytest.fixture
def cargo() -> Cargo:
    return Cargo(id="cargo-stuck-1", owner="test-user", managed=False)


def _manager(driver: FakeDriver, db: AsyncSession, settings: Settings) -> SessionManager:
    with patch("app.managers.session.session.get_settings", return_value=settings):
        return SessionManager(driver=driver, db_session=db)


async def _add_session(db: AsyncSession, profile: ProfileConfig, **fields) -> Session:
    sandbox = Sandbox(id="sandbox-stuck-1", owner="test-user", profile_id=profile.id)
    db.add(sandbox)
    session = Session(
        id="sess-stuck-1",
        sandbox_id=sandbox.id,
        runtime_type="ship",
        profile_id=profile.id,
        desired_state=SessionStatus.PENDING,
        observed_state=SessionStatus.PENDING,
        **fields,
    )
    db.add(session)
    await db.commit()
    return session


async def _reload(db: AsyncSession, session_id: str) -> Session:
    await db.rollback()
    db.expire_all()
    result = await db.execute(select(Session).where(Session.id == session_id))
    return result.scalars().one()


async def _ready(*_args, **_kwargs) -> None:
    return None


class TestFailedFinalCommit:
    async def test_commit_failure_after_ready_destroys_container_and_marks_failed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
    ):
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        monkeypatch.setattr(manager, "_wait_for_ready", _ready)
        session = await _add_session(db_session, profile)

        # The RUNNING commit fails inside flush, like the pool timeout did.
        def fail_running_update(_mapper, _connection, target):
            if target.observed_state == SessionStatus.RUNNING:
                raise PoolTimeoutError("QueuePool limit of size 5 overflow 10 reached")

        event.listen(Session, "before_update", fail_running_update)
        try:
            with pytest.raises(PoolTimeoutError):
                await manager.ensure_running(session=session, cargo=cargo, profile=profile)
        finally:
            event.remove(Session, "before_update", fail_running_update)

        refreshed = await _reload(db_session, "sess-stuck-1")
        assert refreshed.observed_state == SessionStatus.FAILED
        assert refreshed.container_id is None
        assert refreshed.endpoint is None
        assert driver.destroy_calls == ["fake-container-1"]

        # The next request starts a new container instead of "Session is starting".
        again = await manager.ensure_running(session=refreshed, cargo=cargo, profile=profile)
        assert again.observed_state == SessionStatus.RUNNING
        assert again.container_id == "fake-container-2"


class TestInterruptedStart:
    async def test_starting_with_healthy_container_is_adopted(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
    ):
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        session = await _add_session(db_session, profile)
        container_id = await driver.create(session=session, profile=profile, cargo=cargo)
        endpoint = await driver.start(container_id, runtime_port=8123)
        session.container_id = container_id
        session.desired_state = SessionStatus.RUNNING
        session.observed_state = SessionStatus.STARTING
        session.last_observed_at = utcnow()  # recent: adoption does not wait for staleness
        await db_session.commit()

        async def healthy(endpoint_arg: str, runtime_type: str) -> bool:
            assert endpoint_arg == endpoint
            return True

        monkeypatch.setattr(manager, "_runtime_healthy", healthy)

        result = await manager.ensure_running(session=session, cargo=cargo, profile=profile)

        assert result.observed_state == SessionStatus.RUNNING
        assert result.endpoint == endpoint
        assert result.container_id == container_id
        assert len(driver.create_calls) == 1  # only the setup's
        assert driver.destroy_calls == []
        refreshed = await _reload(db_session, "sess-stuck-1")
        assert refreshed.observed_state == SessionStatus.RUNNING

    async def test_recent_starting_without_healthy_runtime_still_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
    ):
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        session = await _add_session(db_session, profile)
        session.container_id = "fake-container-gone"
        session.desired_state = SessionStatus.RUNNING
        session.observed_state = SessionStatus.STARTING
        session.last_observed_at = utcnow()
        await db_session.commit()

        with pytest.raises(SessionNotReadyError):
            await manager.ensure_running(session=session, cargo=cargo, profile=profile)

        assert driver.destroy_calls == []
        assert driver.create_calls == []

    @pytest.mark.parametrize("started_at", ["stale", None])
    async def test_stale_starting_is_reset_and_restarted(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
        started_at: str | None,
    ):
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        monkeypatch.setattr(manager, "_wait_for_ready", _ready)
        session = await _add_session(db_session, profile)
        session.container_id = "fake-container-gone"
        session.desired_state = SessionStatus.RUNNING
        session.observed_state = SessionStatus.STARTING
        session.last_observed_at = (
            utcnow() - timedelta(seconds=session_module.STALE_START_SECONDS + 1)
            if started_at
            else None
        )
        await db_session.commit()

        result = await manager.ensure_running(session=session, cargo=cargo, profile=profile)

        assert driver.destroy_calls == ["fake-container-gone"]
        assert result.observed_state == SessionStatus.RUNNING
        assert result.container_id == "fake-container-1"

    async def test_unrecorded_leftover_container_is_removed_before_create(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
    ):
        # A start created the container, then failed to commit its id: the row
        # has no container_id but a container named after the session exists.
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        monkeypatch.setattr(manager, "_wait_for_ready", _ready)
        session = await _add_session(db_session, profile)
        leftover = await driver.create(session=session, profile=profile, cargo=cargo)
        other = Session(
            id="sess-other",
            sandbox_id="sandbox-other",
            runtime_type="ship",
            profile_id=profile.id,
        )
        others_container = await driver.create(session=other, profile=profile, cargo=cargo)
        session.desired_state = SessionStatus.RUNNING
        session.observed_state = SessionStatus.STARTING
        session.last_observed_at = None
        await db_session.commit()

        result = await manager.ensure_running(session=session, cargo=cargo, profile=profile)

        assert result.observed_state == SessionStatus.RUNNING
        assert leftover not in driver._containers
        assert others_container in driver._containers
        assert result.container_id == "fake-container-3"

    async def test_start_in_flight_is_not_touched(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_session: AsyncSession,
        fake_settings: Settings,
        profile: ProfileConfig,
        cargo: Cargo,
    ):
        driver = FakeDriver()
        manager = _manager(driver, db_session, fake_settings)
        session = await _add_session(db_session, profile)
        session.observed_state = SessionStatus.STARTING
        session.last_observed_at = None
        await db_session.commit()

        monkeypatch.setattr(session_module, "_starts_in_flight", {"sess-stuck-1"})
        with pytest.raises(SessionNotReadyError):
            await manager.ensure_running(session=session, cargo=cargo, profile=profile)
        assert driver.create_calls == []


class TestLockWaitersReleaseConnections:
    async def test_waiting_on_sandbox_lock_holds_no_db_connection(
        self,
        tmp_path,
        fake_settings: Settings,
    ):
        # One pooled connection: a waiter that kept it would starve everyone else.
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'bay.db'}",
            pool_size=1,
            max_overflow=0,
            pool_timeout=1,
        )
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async with factory() as setup:
            setup.add(Cargo(id="cargo-lock-1", owner="test-user", managed=False))
            setup.add(
                Sandbox(
                    id="sandbox-lock-1",
                    owner="test-user",
                    profile_id="python-gpu",
                    cargo_id="cargo-lock-1",
                )
            )
            await setup.commit()

        driver = FakeDriver()
        lock = await get_sandbox_lock("sandbox-lock-1")
        await lock.acquire()  # another request is starting this sandbox
        try:
            async with factory() as waiter_db:
                with (
                    patch("app.managers.sandbox.sandbox.get_settings", return_value=fake_settings),
                    patch("app.managers.cargo.cargo.get_settings", return_value=fake_settings),
                    patch("app.managers.session.session.get_settings", return_value=fake_settings),
                ):
                    waiter_mgr = SandboxManager(driver=driver, db_session=waiter_db)
                waiter_mgr._session_mgr._wait_for_ready = _ready
                # Like a request handler: load the sandbox first (opens a transaction).
                sandbox = (
                    (await waiter_db.execute(select(Sandbox).where(Sandbox.id == "sandbox-lock-1")))
                    .scalars()
                    .one()
                )
                waiter = asyncio.create_task(waiter_mgr.ensure_running(sandbox))
                await asyncio.sleep(0.2)
                assert not waiter.done()

                # The lock holder must still be able to use the database.
                async with factory() as holder_db:
                    await holder_db.execute(text("SELECT 1"))
                    await holder_db.commit()

                lock.release()
                session = await asyncio.wait_for(waiter, timeout=10)
                assert session.observed_state == SessionStatus.RUNNING
        finally:
            if lock.locked():
                lock.release()
            await engine.dispose()
