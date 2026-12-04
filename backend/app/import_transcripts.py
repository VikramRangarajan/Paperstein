"""Copy local run transcripts into the database (an operator tool).

The agent runner writes each Project's transcript to a file on the machine it
ran on (``Project.transcript_path``). A hosted copy of the data has no such
files, so this command stores each readable file's text as a
:class:`~app.models.Project_Transcript` row in the database ``DATABASE_URL``
points at. The transcript endpoint serves those rows first.

Run it from the backend directory on the machine that has the files::

    DATABASE_URL=<hosted url> python -m app.import_transcripts

Relative ``transcript_path`` values resolve against the working directory (or
``--base``). Re-running replaces stored copies with the current file contents.
"""

import argparse
import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.db import create_engine, create_session_factory, create_tables
from app.models import Project, Project_Transcript, utc_now


async def import_transcripts(session: AsyncSession, base: Path) -> tuple[int, list[str]]:
    """Store every readable transcript file; return ``(stored, missing paths)``."""
    result = await session.execute(select(Project))
    stored = 0
    missing: list[str] = []
    for project in result.scalars().all():
        if project.transcript_path is None:
            continue
        path = Path(project.transcript_path)
        if not path.is_absolute():
            path = base / path
        try:
            content = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            missing.append(project.transcript_path)
            continue
        existing = await session.get(Project_Transcript, project.id)
        if existing is None:
            session.add(Project_Transcript(project_id=project.id, content=content))
        else:
            existing.content = content
            existing.updated_at = utc_now()
            session.add(existing)
        stored += 1
    await session.commit()
    return stored, missing


async def run(base: Path) -> tuple[int, list[str]]:
    """Ensure the tables exist, import, and dispose of the engine."""
    await create_tables()
    engine = create_engine()
    try:
        async with create_session_factory(engine)() as session:
            return await import_transcripts(session, base)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    """Parse arguments, run the import, and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", type=Path, default=Path.cwd(), help="base for relative paths")
    args = parser.parse_args(argv)
    stored, missing = asyncio.run(run(args.base))
    print(f"Stored {stored} transcript(s).")
    for path in missing:
        print(f"Missing file: {path}")


if __name__ == "__main__":  # pragma: no cover - module entry point
    main()
