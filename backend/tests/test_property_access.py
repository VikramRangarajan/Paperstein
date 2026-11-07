"""Property-based test for the Project access invariant (design.md Property 2).

Feature: backend-systems-design, Property 2: Private access invariant.

Property 2 (design.md, validates Req 11.3, 11.4, 11.5): "For any Project and any
User, the User may read or modify the Project if and only if the Project is
public (read only) or the User holds a Membership in the Project's Owning_Team; a
private Project is never readable or modifiable by a non-member."

This drives the REAL production access code as a genuine black box through the
public ``/api`` HTTP surface (an httpx2 ``ASGITransport`` against the real
``app`` from :mod:`app.main`), exactly like :mod:`tests.test_e2e_pipeline` and
:mod:`tests.test_projects_retrieval`. Three real routes together realise the
access decision and are all exercised here:

* ``GET /api/projects/{project_id}``, the visibility-aware read
  (:func:`app.routes.projects.get_project`): a ``private`` Project is ``403`` for
  a non-member, a ``public`` Project is readable by any resolved User but a
  non-member receives only the discovery-safe subset with the team-private
  operational diagnostics withheld;
* ``POST /api/teams/{team_id}/projects``, the member-guarded submit/modify path
  (:func:`app.routes.projects.submit_project` behind
  :func:`app.deps.require_team_member`): a non-member is ``403`` regardless of
  any Project's visibility;
* ``GET /api/teams/{team_id}/projects``, the member-guarded team listing (same
  guard), another modify-adjacent member-only surface.

The ONLY faked layer below the HTTP boundary is the database: there is no local
Postgres, so the predicate-aware in-memory :class:`~tests.e2e_support.Store` /
:class:`~tests.e2e_support.FakeSession` stand in, shared via
:func:`app.db.get_session_factory` and the ``get_session`` dependency override.
Because the fake honours the ``WHERE`` predicate faithfully (see
:mod:`tests.fake_session`), the real Membership lookup
``select(Membership).where(user_id == ..., team_id == ...)`` in both
:func:`app.deps.require_team_member` and
:func:`app.routes.projects.get_project` is genuinely evaluated against the seeded
rows, so the access decision is the production code's, not a reimplementation.
:func:`app.pipeline.launch.launch_pipeline` is replaced with a no-op so a
successful (member) submit does not start any background pipeline work; the
access decision has already been made by the time the handler would launch it.

Hypothesis seeds Users/Teams/Memberships/Projects from strategies: a Project with
visibility in ``{public, private}`` owned by a team, and an acting User who is
either a member of that team (with a generated role) or a non-member. The oracle
is the invariant itself, applied to every example:

* READ allowed (``200``) iff the Project is ``public`` OR the User is a member;
  a non-member reading a ``private`` Project is ``403``; a non-member reading a
  ``public`` Project is ``200`` but with ``error_message``, ``rejection_reason``,
  ``fix_records`` and ``report`` all withheld.
* MODIFY (the member-guarded submit and team listing) allowed iff the User is a
  member; a non-member is ``403`` whatever the Project's visibility.

Determinism: each example runs the async driver in a fresh event loop via
``asyncio.run`` and resets the ``app`` dependency overrides / pipeline seam in a
``finally`` so examples never leak state into one another.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import httpx2
from hypothesis import given, settings
from hypothesis import strategies as st

from app import db
from app.db import get_session
from app.main import app
from app.models import (
    Fix_Record,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
    Report,
    Repository_Reference,
    Role,
    User,
    Visibility,
)
from app.pipeline.providers import reset_providers, use_edge_builder, use_embedding_service
from app.routes import projects
from app.security import create_access_token
from tests.auth_helpers import bearer, make_user
from tests.e2e_support import FakeSession, FakeSessionFactory, Store
from tests.fakes import FakeEdgeBuilder, FakeEmbeddingService

_REPO_URL = "https://github.com/acme/demo"


def _seed_store(
    *,
    visibility: Visibility,
    is_member: bool,
    role: Role,
) -> tuple[Store, UUID, str]:
    """Build a predicate-aware store seeded for one access example.

    Seeds a Team that owns a single Project of the requested ``visibility`` (with
    its Paper, a linked Repository_Reference, and the team-private diagnostics
    populated so the discovery-safe subset is observable), plus an acting User
    whose ``auth_reference`` is returned for the ``X-Auth-Reference`` header. When
    ``is_member`` the acting User is given a Membership in the owning Team with
    the generated ``role``; otherwise no Membership row exists, so the real
    predicate-aware Membership lookup resolves nothing and the production guards
    see a genuine non-member. Returns ``(store, project_id, token)``.
    """
    store = Store()

    user = _seed_user(store, "Actor", f"actor-{uuid4()}")
    team_id = uuid4()
    paper_id = uuid4()
    repo_id = uuid4()

    repository = Repository_Reference(id=repo_id, host_url=_REPO_URL, owner="acme", name="demo")
    paper = Paper(id=paper_id, source_ref="arxiv:1234.5678", repository_reference_id=repo_id)
    project = Project(
        name="demo",
        team_id=team_id,
        paper_id=paper_id,
        created_by_user_id=user.id,
        visibility=visibility,
        status="failed",
        repo_url=_REPO_URL,
        error_message="agent timed out",
        rejection_reason="needs a GPU",
    )
    fix = Fix_Record(project_id=project.id, category="dependencies", summary="pinned deps")
    report = Report(
        project_id=project.id,
        reproduced=[],
        not_reproduced=[],
        repo_url=_REPO_URL,
        rejected_for_resources=False,
        rejection_reason=None,
        summary="internal summary",
    )

    store.repositories[repo_id] = repository
    store.papers[paper_id] = paper
    store.projects[project.id] = project
    store.fix_records.append(fix)
    store.reports[report.id] = report
    # Every API-created Team owns one Knowledge_Base; seed it so a member's
    # successful submit can auto-add the Paper to the Team KB (Req 14.1).
    knowledge_base = Knowledge_Base(team_id=team_id)
    store.knowledge_bases[knowledge_base.id] = knowledge_base

    if is_member:
        membership = Membership(user_id=user.id, team_id=team_id, role=role)
        store.memberships[membership.id] = membership

    return store, project.id, create_access_token(user.id)


def _seed_user(store: Store, name: str, username: str) -> User:
    """Seed a User into ``store`` and return it."""
    user = make_user(name=name, username=username)
    store.users[user.id] = user
    return user


def _install_store(store: Store) -> None:
    """Point both DB seams at ``store`` and stub the pipeline-launch seam.

    Overrides the request-path ``get_session`` dependency (yielding a
    :class:`~tests.e2e_support.FakeSession` over ``store``) and the session
    factory, and replaces :func:`app.routes.projects.launch_pipeline` with a
    no-op so a member's successful submit does not spawn background work after the
    access decision has been made.
    """
    factory = FakeSessionFactory(store)
    db.get_session_factory = lambda: factory  # type: ignore[assignment]

    async def _override_get_session() -> AsyncGenerator[FakeSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    projects.launch_pipeline = lambda project_id, started_by_user_id: None  # type: ignore[assignment]
    # A member's submit auto-adds to the Team KB, reaching the KB seams.
    use_embedding_service(FakeEmbeddingService())
    use_edge_builder(FakeEdgeBuilder())


def _client() -> httpx2.AsyncClient:
    """An in-process httpx2 client speaking to the real ASGI ``app``."""
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


@settings(max_examples=200, deadline=None)
@given(
    visibility=st.sampled_from(("public", "private")),
    is_member=st.booleans(),
    role=st.sampled_from(("leader", "member")),
)
def test_property2_access_invariant(visibility: Visibility, is_member: bool, role: Role) -> None:
    """Property 2: read/modify is allowed iff public-read or owning-team membership.

    Drives the REAL access routes through ``/api`` for a Hypothesis-generated
    (visibility, membership, role) example and checks the production decision
    against the invariant oracle:

    * READ (``GET /api/projects/{id}``): ``200`` iff ``public`` OR member; a
      non-member + ``private`` is ``403``; a non-member + ``public`` is ``200``
      but with every team-private diagnostic withheld. A member always sees the
      full payload (diagnostics present).
    * MODIFY (``POST /api/teams/{team_id}/projects`` and the member-guarded
      ``GET /api/teams/{team_id}/projects`` listing): ``200``/``201`` iff member,
      ``403`` otherwise, independent of the Project's visibility.
    """
    store, project_id, token = _seed_store(visibility=visibility, is_member=is_member, role=role)
    original_factory = db.get_session_factory
    original_launch = projects.launch_pipeline
    _install_store(store)

    headers = bearer(token)
    team_id = store.projects[project_id].team_id

    async def _drive() -> None:
        async with _client() as client:
            read = await client.get(f"/api/projects/{project_id}", headers=headers)
            submit = await client.post(
                f"/api/teams/{team_id}/projects",
                json={
                    "name": "E2E Project",
                    "source_ref": "arxiv:9999.0000",
                    "repository_url": _REPO_URL,
                },
                headers=headers,
            )
            listing = await client.get(f"/api/teams/{team_id}/projects", headers=headers)

        # --- READ invariant (Req 11.3, 11.4) --------------------------------
        read_allowed = (visibility == "public") or is_member
        if read_allowed:
            assert read.status_code == 200
            body = read.json()
            assert body["id"] == str(project_id)
            if is_member:
                # A member of the owning team sees the full payload: the
                # team-private operational diagnostics are present.
                assert body["error_message"] == "agent timed out"
                assert body["report"] is not None
            else:
                # A non-member reading a public Project gets only the
                # discovery-safe subset; diagnostics are withheld (Req 11.4).
                assert body["error_message"] is None
                assert body["rejection_reason"] is None
                assert body["fix_records"] is None
                assert body["report"] is None
        else:
            # A private Project is never readable by a non-member (Req 11.3).
            assert not is_member and visibility == "private"
            assert read.status_code == 403

        # --- MODIFY invariant (Req 11.3, 11.5) ------------------------------
        # The member-guarded submit and team-listing routes allow the request
        # iff the acting User holds a Membership in the owning Team, regardless
        # of any Project's visibility.
        if is_member:
            assert submit.status_code == 201
            assert listing.status_code == 200
        else:
            assert submit.status_code == 403
            assert listing.status_code == 403
            # A rejected non-member submit creates no Project.
            assert all(existing.id == project_id for existing in store.projects.values())

    try:
        asyncio.run(_drive())
    finally:
        # Reset every seam this example touched so nothing leaks into the next
        # example (or another test): the dependency overrides, the session
        # factory, and the pipeline-launch stub.
        app.dependency_overrides.clear()
        db.get_session_factory = original_factory  # type: ignore[assignment]
        projects.launch_pipeline = original_launch  # type: ignore[assignment]
        reset_providers()
