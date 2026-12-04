"""Operator command: create an account (and optionally add it to a team).

Self-service sign-up is disabled on the public deployment, so the operator
creates accounts with this command::

    cd backend && python -m app.create_user --username judge --name "Kiroween judge" \\
        --team-id <team uuid>

Unlike :mod:`app.seed`, it works against any ``DATABASE_URL``. The password is
read from ``PAPERSTEIN_NEW_USER_PASSWORD`` when set, otherwise a random one is
generated. The username and password are printed once to stdout and never
logged, so that output is the only place the operator sees the password.
"""

import argparse
import asyncio
import os
import secrets
from uuid import UUID

from pydantic import ValidationError
from sqlmodel import select

from app.db import create_engine, create_session_factory, create_tables
from app.models import Membership, Team, User
from app.routes.auth import SignUpRequest
from app.security import hash_password

PASSWORD_ENV = "PAPERSTEIN_NEW_USER_PASSWORD"


def resolve_password() -> str:
    """Return the password from the environment, or a fresh random one."""
    return os.environ.get(PASSWORD_ENV) or secrets.token_urlsafe(18)


async def create_user(
    *, username: str, name: str, password: str, team_id: UUID | None = None
) -> str:
    """Create the user (and team membership); return a message for the console.

    Raises:
        ValueError: when the fields fail the sign-up constraints, the username is
            taken, or ``team_id`` names no existing team.
    """
    try:
        request = SignUpRequest(name=name, username=username, password=password)
    except ValidationError as exc:
        fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
        raise ValueError(f"Invalid {fields} (same limits as sign-up).") from exc

    engine = create_engine()
    try:
        await create_tables()
        async with create_session_factory(engine)() as session:
            taken = await session.execute(select(User).where(User.username == request.username))
            if taken.scalars().first() is not None:
                raise ValueError(f"Username {request.username!r} already exists.")
            if team_id is not None and await session.get(Team, team_id) is None:
                raise ValueError(f"Team {team_id} does not exist.")
            user = User(
                name=request.name,
                username=request.username,
                password_hash=hash_password(request.password),
            )
            session.add(user)
            await session.flush()
            lines = [f"Created user {user.username!r}."]
            if team_id is not None:
                found = await session.execute(
                    select(Membership).where(
                        Membership.user_id == user.id, Membership.team_id == team_id
                    )
                )
                if found.scalars().first() is None:
                    session.add(Membership(user_id=user.id, team_id=team_id, role="member"))
                    lines.append(f"Added to team {team_id} as member.")
                else:
                    lines.append(f"Already a member of team {team_id}.")
            await session.commit()
    finally:
        await engine.dispose()
    lines.append(f"username: {request.username}")
    lines.append(f"password: {request.password}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point for ``python -m app.create_user``."""
    parser = argparse.ArgumentParser(
        prog="python -m app.create_user",
        description="Create an account; the password is printed once to stdout.",
    )
    parser.add_argument("--username", required=True)
    parser.add_argument("--name", required=True, help="display name")
    parser.add_argument("--team-id", type=UUID, help="existing team to join as a member")
    args = parser.parse_args(argv)
    try:
        message = asyncio.run(
            create_user(
                username=args.username,
                name=args.name,
                password=resolve_password(),
                team_id=args.team_id,
            )
        )
    except ValueError as exc:
        parser.exit(1, f"error: {exc}\n")
    print(message)


if __name__ == "__main__":  # pragma: no cover - thin shim over main(), which is tested
    main()
