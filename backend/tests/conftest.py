"""Shared pytest configuration.

Sets a ``JWT_SECRET`` for the whole test session so token signing/verification
(:mod:`app.security`) and the startup validation in the app lifespan work under
a bare ``uv run pytest`` without each test wiring the env var itself. Individual
tests still ``monkeypatch.setenv`` / ``delenv`` to exercise the missing-secret
and wrong-secret paths; this only provides the default.
"""

import os

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-at-least-32-bytes-long!!")
