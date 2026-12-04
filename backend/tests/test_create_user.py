"""Tests for the ``python -m app.create_user`` operator command (DB-free)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from app import create_user as cu
from app.models import Membership, Team, User
from app.security import verify_password
from tests.fake_session import FakeResult, filter_rows


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Engine:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


class _Session:
    def __init__(self, users: list[User], teams: list[Team], members: list[Membership]) -> None:
        self.users = users
        self.teams = teams
        self.members = members
        self.pending: list[object] = []
        self.committed = False

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, statement: Any) -> FakeResult:
        entity = statement.column_descriptions[0]["entity"]
        rows: list[object] = list(self.users if entity is User else self.members)
        return FakeResult(filter_rows(rows, statement.whereclause))

    async def get(self, model: type, key: UUID) -> Team | None:
        assert model is Team
        return next((t for t in self.teams if t.id == key), None)

    def add(self, obj: object) -> None:
        self.pending.append(obj)

    async def flush(self) -> None:
        for obj in self.pending:
            if isinstance(obj, User):
                self.users.append(obj)

    async def commit(self) -> None:
        for obj in self.pending:
            if isinstance(obj, Membership):
                self.members.append(obj)
        self.committed = True


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.engine = _Engine()
        self.users: list[User] = []
        self.teams: list[Team] = []
        self.members: list[Membership] = []
        self.session = _Session(self.users, self.teams, self.members)
        self.tables_created = False

        async def _create() -> None:
            self.tables_created = True

        monkeypatch.setattr(cu, "create_engine", lambda: self.engine)
        monkeypatch.setattr(cu, "create_tables", _create)
        monkeypatch.setattr(cu, "create_session_factory", lambda eng: lambda: self.session)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


@pytest.mark.anyio
async def test_creates_user_with_hashed_password(world: _World) -> None:
    message = await cu.create_user(username="judge", name="Judge", password="s3cretpw!")

    assert world.tables_created and world.session.committed and world.engine.disposed
    (user,) = world.users
    assert user.username == "judge" and user.password_hash != "s3cretpw!"
    assert verify_password("s3cretpw!", user.password_hash)
    assert world.members == []
    assert message.splitlines()[-2:] == ["username: judge", "password: s3cretpw!"]


@pytest.mark.anyio
async def test_adds_the_user_to_an_existing_team_as_member(world: _World) -> None:
    team = Team(name="Judges")
    world.teams.append(team)

    message = await cu.create_user(
        username="judge", name="Judge", password="s3cretpw!", team_id=team.id
    )

    (member,) = world.members
    assert member.team_id == team.id and member.user_id == world.users[0].id
    assert member.role == "member"
    assert f"Added to team {team.id} as member." in message


@pytest.mark.anyio
async def test_skips_membership_that_already_exists(world: _World, monkeypatch) -> None:
    team = Team(name="Judges")
    world.teams.append(team)
    # A fresh user cannot already be a member, so make the lookup find a row.
    existing = Membership(user_id=uuid4(), team_id=team.id)
    original = world.session.execute

    async def _execute(statement: Any) -> FakeResult:
        if statement.column_descriptions[0]["entity"] is Membership:
            return FakeResult([existing])
        return await original(statement)

    monkeypatch.setattr(world.session, "execute", _execute)

    message = await cu.create_user(
        username="judge", name="Judge", password="s3cretpw!", team_id=team.id
    )

    assert world.members == []
    assert f"Already a member of team {team.id}." in message


@pytest.mark.anyio
async def test_refuses_an_existing_username(world: _World) -> None:
    world.users.append(User(name="Old", username="judge", password_hash="x"))

    with pytest.raises(ValueError, match="already exists"):
        await cu.create_user(username="judge", name="Judge", password="s3cretpw!")

    assert len(world.users) == 1 and not world.session.committed and world.engine.disposed


@pytest.mark.anyio
async def test_fails_clearly_for_an_unknown_team(world: _World) -> None:
    team_id = uuid4()

    with pytest.raises(ValueError, match=f"Team {team_id} does not exist"):
        await cu.create_user(username="judge", name="Judge", password="s3cretpw!", team_id=team_id)

    assert world.users == [] and not world.session.committed


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"password": "short"}, "password"),
        ({"username": ""}, "username"),
        ({"name": ""}, "name"),
    ],
)
async def test_applies_the_sign_up_constraints(
    world: _World, kwargs: dict[str, str], field: str
) -> None:
    fields = {"username": "judge", "name": "Judge", "password": "s3cretpw!"} | kwargs

    with pytest.raises(ValueError, match=f"Invalid {field}"):
        await cu.create_user(
            username=fields["username"], name=fields["name"], password=fields["password"]
        )

    assert not world.tables_created


def test_resolve_password_prefers_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cu.PASSWORD_ENV, "from-the-env-123")
    assert cu.resolve_password() == "from-the-env-123"


def test_resolve_password_generates_a_strong_random_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cu.PASSWORD_ENV, raising=False)
    first, second = cu.resolve_password(), cu.resolve_password()
    assert first != second and len(first) >= 24


def test_main_prints_the_result_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    team_id = uuid4()
    seen: dict[str, object] = {}

    async def _create(**kwargs: object) -> str:
        seen.update(kwargs)
        return "done"

    monkeypatch.setenv(cu.PASSWORD_ENV, "from-the-env-123")
    monkeypatch.setattr(cu, "create_user", _create)

    cu.main(["--username", "judge", "--name", "Judge", "--team-id", str(team_id)])

    assert capsys.readouterr().out == "done\n"
    assert seen == {
        "username": "judge",
        "name": "Judge",
        "password": "from-the-env-123",
        "team_id": team_id,
    }


def test_main_without_team_passes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def _create(**kwargs: object) -> str:
        seen.update(kwargs)
        return "done"

    monkeypatch.setattr(cu, "create_user", _create)
    cu.main(["--username", "judge", "--name", "Judge"])
    assert seen["team_id"] is None


def test_main_reports_errors_on_stderr_with_exit_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def _create(**kwargs: object) -> str:
        raise ValueError("Username 'judge' already exists.")

    monkeypatch.setattr(cu, "create_user", _create)

    with pytest.raises(SystemExit) as exit_info:
        cu.main(["--username", "judge", "--name", "Judge"])

    captured = capsys.readouterr()
    assert exit_info.value.code == 1
    assert captured.out == ""
    assert "already exists" in captured.err
