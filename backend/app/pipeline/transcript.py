"""Per-project live agent-transcript streaming.

The orchestrator launches one long-running Kiro CLI agent per Project and
live-streams its combined stdout/stderr into a per-project markdown file so a run
can be watched in near-real-time and a crash always leaves a partial transcript
on disk (the user-confirmed monitoring design, option C). This streamed output is
the **source of truth** for monitoring: it cannot be skipped by the agent and
survives a crash, unlike the agent's own ``/transcript save`` copy (a nice-to-have
the prompt also asks for).

This module holds the small, side-effect-light pieces so they are testable
without a real subprocess:

* :func:`transcript_path_for` builds the per-project ``<base>/<project_id>.md``
  path and ensures the base directory exists. The base directory is configurable
  via the ``PAPERSTEIN_TRANSCRIPT_DIR`` environment variable and defaults to
  :data:`DEFAULT_TRANSCRIPT_DIR` (a ``transcripts/`` directory under the
  repo/data root).
* :func:`write_transcript_header` opens the file and writes a small markdown
  header so even a zero-output run leaves a readable, timestamped file.
* :func:`stream_lines_to_file` consumes an async iterator of decoded lines and
  appends each to the open file, flushing after every line so a watcher (or a
  crash) sees output as it arrives. It takes an *async iterator* rather than a
  live process, so a test drives it with a canned async generator / list and
  asserts the file contents — the genuinely-unreachable subprocess exec that
  produces the real line stream lives in :mod:`app.pipeline.agent_runner` and is
  the only part marked ``# pragma: no cover``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from uuid import UUID

DEFAULT_TRANSCRIPT_DIR = Path("transcripts")
"""Default base directory for per-project transcripts, relative to the process's
working directory. Overridden by the ``PAPERSTEIN_TRANSCRIPT_DIR`` env var."""

_TRANSCRIPT_DIR_ENV = "PAPERSTEIN_TRANSCRIPT_DIR"


def transcript_base_dir() -> Path:
    """Return the configured base directory for transcripts.

    Reads ``PAPERSTEIN_TRANSCRIPT_DIR`` from the environment when set and
    non-empty, else falls back to :data:`DEFAULT_TRANSCRIPT_DIR`. Pure except for
    the env read; does not create the directory (see :func:`transcript_path_for`).
    """
    configured = os.environ.get(_TRANSCRIPT_DIR_ENV)
    if configured:
        return Path(configured)
    return DEFAULT_TRANSCRIPT_DIR


def transcript_path_for(project_id: UUID) -> Path:
    """Return the per-project transcript path, creating the base directory.

    Builds ``<base>/<project_id>.md`` under :func:`transcript_base_dir` and
    ensures the base directory exists (``mkdir -p`` semantics), so the caller can
    open the returned path for writing immediately. The path is stable per
    Project, so re-launching a Project reuses (and overwrites) its transcript.
    """
    base = transcript_base_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{project_id}.md"


def write_transcript_header(handle: TextIO, project_id: UUID) -> None:
    """Write a small markdown header into ``handle`` for ``project_id``.

    Gives even a zero-output run a readable, timestamped transcript. Flushed so
    the header is on disk before the first streamed line. Pure except for the
    write/flush side effect and the UTC clock read.
    """
    stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
    handle.write("# Paperstein agent transcript\n\n")
    handle.write(f"- Project: `{project_id}`\n")
    handle.write(f"- Started: {stamp}\n\n")
    handle.write("```text\n")
    handle.flush()


async def stream_lines_to_file(lines: AsyncIterator[str], handle: TextIO) -> None:
    """Append each line from ``lines`` to ``handle``, flushing after each.

    Consumes the async iterator to exhaustion, writing every decoded line to the
    open file handle and flushing immediately so a near-real-time watcher — or a
    crash — sees output as it arrives. A line that does not already end in a
    newline gets one appended, so the transcript stays line-oriented regardless
    of how the stream chunked the agent's output. Takes an async iterator (not a
    process) so it is fully testable with a canned generator; the real
    subprocess line source is assembled in :mod:`app.pipeline.agent_runner`.
    """
    async for line in lines:
        text = line if line.endswith("\n") else f"{line}\n"
        handle.write(text)
        handle.flush()
