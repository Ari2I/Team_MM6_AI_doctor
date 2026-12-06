"""Две настоящие DB-транзакции: bootstrap и последний активный admin."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import AuthSettings
from app.models import User, UserRole
from app.services.account_admin import AccountAdminError, AccountAdminService
from app.services.passwords import PasswordService

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_POSTGRES_TESTS") != "1", reason="Нужен PostgreSQL и RUN_POSTGRES_TESTS=1"
)


@pytest.fixture
def concurrent_factory() -> Iterator[sessionmaker[Session]]:
    from app.db.session import engine

    schema = "auth_race_" + uuid4().hex
    isolated = None
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            scripts = ScriptDirectory.from_config(
                Config(str(Path(__file__).parents[1] / "alembic.ini"))
            )
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions())):
                    revision.module.upgrade()
        isolated = create_engine(
            engine.url,
            hide_parameters=True,
            connect_args={"options": f"-c search_path={schema} -c lock_timeout=10000"},
        )
        yield sessionmaker(bind=isolated)
    finally:
        if isolated is not None:
            isolated.dispose()
        # Only this fixture's newly created random schema is ever removed.
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


def test_concurrent_bootstrap_and_last_admin(concurrent_factory: sessionmaker[Session]) -> None:
    passwords = PasswordService(AuthSettings(hashing_profile="test"))
    barrier = Barrier(2)

    def bootstrap(login: str) -> bool:
        service = AccountAdminService(concurrent_factory, passwords)
        barrier.wait(timeout=10)
        try:
            service.create(login, "synthetic phrase race bootstrap", bootstrap=True)
            return True
        except AccountAdminError as error:
            assert error.code == "admin_exists"
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(bootstrap, ["synthetic.admin1", "synthetic.admin2"])) == [
            False,
            True,
        ]
    service = AccountAdminService(concurrent_factory, passwords)
    second = service.create("synthetic.backup", "synthetic phrase race backup", UserRole.ADMIN)
    with concurrent_factory() as session:
        first = session.scalar(select(User.id).where(User.id != second))
    barrier = Barrier(2)

    def deactivate(identifier: object) -> bool:
        local_service = AccountAdminService(concurrent_factory, passwords)
        barrier.wait(timeout=10)
        try:
            local_service.set_active(identifier, active=False)
            return True
        except AccountAdminError as error:
            assert error.code == "last_admin"
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(deactivate, [first, second])) == [False, True]
    with concurrent_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(User)
                .where(User.is_active.is_(True), User.role == UserRole.ADMIN)
            )
            == 1
        )
