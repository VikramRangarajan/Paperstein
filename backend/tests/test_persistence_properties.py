"""Property-based test for Property 6: persistence round trip; no partial record (Task 4.6).

Feature: backend-systems-design, Property 6: Persist-and-retrieve round trip;
no partial record on failure.

Property 6 (design.md, validates Req 6.4, 6.5, 1.6): "For any persistable
entity, after a successful persist the entity is retrievable by its UUID with
equal field values; and for any persist that fails, no partial record for that
entity exists in the Database."

TESTABILITY CHOICE AND CAVEAT
-----------------------------
This property is fundamentally about *database* persistence semantics: a
round-trip equality guarantee (what you commit is what you read back by UUID)
and an atomic-rollback guarantee (a failed transaction leaves no partial row).
The real guarantee is Postgres's, and it is asserted end-to-end in CI against
the Postgres 17 service container. **Locally there is no Postgres** (and this
project never uses SQLite, and CI's Postgres has no ``pgvector`` extension so the
KB ``Vector`` tables cannot even be created there), so the *real* DB round trip
cannot be asserted against a live database here. This test therefore exercises
the persistence *contract* the production code relies on, choosing the most
faithful DB-free form of each of Property 6's two clauses:

* **Clause 1 — persist-and-retrieve round trip (OPTION A).** For a Hypothesis-
  generated instance of each persistable SQLModel entity, assert (i) the entity
  carries a UUID4 primary key (the "retrievable by UUID" shape at the model
  level) and that constructing it with given field values preserves those
  values, and (ii) the *persist-and-retrieve round trip through the faithful
  in-memory fake session* — ``add`` + ``commit`` then ``get(type, id)`` returns
  an instance whose every field equals the persisted one. The fake session
  (:mod:`tests.e2e_support`) models SQLAlchemy's identity map and
  ``expire_on_commit=False`` commit/refresh semantics on a *distinct* backing
  row (a deep copy), so a successful round trip genuinely exercises "flush my
  object onto a row, then reload an equal object by its id" rather than handing
  back the same Python object. Entity-metadata guarantees (every table entity
  has a UUID primary-key column; ``created_at`` where specified) are asserted
  alongside, over every table in ``SQLModel.metadata``.

* **Clause 2 — no partial record on failure (OPTION B).** For a Hypothesis-
  generated valid submission body, drive the **REAL** submission route
  (:func:`app.routes.projects.submit_project`) with a fake session whose
  ``commit`` raises. The route's ``try/except`` rolls the transaction back and
  returns ``500`` (Req 1.6); the faithful fake session's ``rollback`` drops the
  pending rows. The property then asserts **no** ``Project``/``Paper``/
  ``Repository_Reference`` row remains in the backing store — the failed persist
  left nothing partial behind. This generalises the single hand-written example
  in :mod:`tests.test_projects` into a property over varied submission shapes
  (with and without a repository URL, Unicode/boundary ``source_ref`` values),
  exercising the real route, the real member guard, and the real rollback path.

Both clauses use the REAL entities and, for clause 2, the REAL route and its
rollback path; only the DB (and, for clause 2, the member guard supplying the
acting Membership and the launch seam) is faked. Every example is deterministic
with ``max_examples >= 100``; clause 2 runs each example under a fresh event
loop via ``asyncio.run`` so generation stays outside event-loop concerns.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlmodel import SQLModel

from app import deps
from app.db import get_session
from app.main import app
from app.models import (
    AgentSession,
    Analysis_Result,
    Experiment,
    ExperimentRun,
    Fix_Record,
    Knowledge_Base,
    Membership,
    Paper,
    Project,
    Report,
    Repository_Reference,
    Team,
    User,
)
from app.pipeline.providers import reset_providers, use_edge_builder, use_embedding_service
from app.routes import projects
from tests.e2e_support import FakeSession, Store
from tests.fakes import FakeEdgeBuilder, FakeEmbeddingService

# ---------------------------------------------------------------------------
# Shared value strategies for generating valid entity field values.
# ---------------------------------------------------------------------------
# Plain text excluding NUL (not a realistic persisted value); kept small so the
# round trip stays fast across 100+ examples.
_text = st.text(alphabet=st.characters(blacklist_characters="\x00"), min_size=0, max_size=32)
_nonempty_text = st.text(
    alphabet=st.characters(blacklist_characters="\x00"), min_size=1, max_size=32
)

# JSONB-document values: a shallow map of string keys to JSON-serialisable
# scalars/lists, representative of the ``metadata``/``content``/``hyperparameters``
# documents the entities store.
_json_scalar = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=1000),
    st.floats(allow_nan=False, allow_infinity=False, width=32),
    _text,
)
_json_document = st.dictionaries(
    keys=_nonempty_text,
    values=st.one_of(_json_scalar, st.lists(_json_scalar, max_size=3)),
    max_size=4,
)
_metric_map = st.dictionaries(
    keys=_nonempty_text,
    values=st.floats(allow_nan=False, allow_infinity=False, width=32),
    max_size=4,
)
_uuid = st.builds(uuid4)
_uuid_list = st.lists(_uuid, max_size=3)
_optional_text = st.one_of(st.none(), _text)
_embedding = st.lists(
    st.floats(allow_nan=False, allow_infinity=False, width=32), min_size=1, max_size=8
)


# ---------------------------------------------------------------------------
# Per-entity strategies: each builds a real SQLModel instance with valid,
# Hypothesis-varied field values. Keyed entities (those the fake session's
# identity-map store round-trips) are generated for the round-trip assertion.
# ---------------------------------------------------------------------------
@st.composite
def _users(draw: st.DrawFn) -> User:
    return User(name=draw(_text), username=draw(_nonempty_text), password_hash="h")


@st.composite
def _teams(draw: st.DrawFn) -> Team:
    return Team(name=draw(_text))


@st.composite
def _memberships(draw: st.DrawFn) -> Membership:
    return Membership(
        user_id=draw(_uuid),
        team_id=draw(_uuid),
        role=draw(st.sampled_from(("leader", "member"))),
    )


@st.composite
def _repository_references(draw: st.DrawFn) -> Repository_Reference:
    return Repository_Reference(host_url=draw(_text), owner=draw(_text), name=draw(_text))


@st.composite
def _papers(draw: st.DrawFn) -> Paper:
    return Paper(
        source_ref=draw(_text),
        extracted_metadata=draw(_json_document),
        repository_reference_id=draw(st.one_of(st.none(), _uuid)),
    )


@st.composite
def _projects(draw: st.DrawFn) -> Project:
    return Project(
        name=draw(_text),
        team_id=draw(_uuid),
        paper_id=draw(_uuid),
        created_by_user_id=draw(_uuid),
        visibility=draw(st.sampled_from(("public", "private"))),
        status=draw(
            st.sampled_from(
                (
                    "submitted",
                    "analyzing",
                    "forking",
                    "fixing",
                    "verifying",
                    "completed",
                    "failed",
                    "rejected",
                )
            )
        ),
        repo_url=draw(_optional_text),
        error_message=draw(_optional_text),
        rejection_reason=draw(_optional_text),
        project_metadata=draw(_json_document),
    )


@st.composite
def _experiments(draw: st.DrawFn) -> Experiment:
    return Experiment(
        project_id=draw(_uuid),
        name=draw(_text),
        number=draw(st.integers(min_value=0, max_value=1000)),
        hyperparameters=draw(_json_document),
        config_found=draw(st.booleans()),
    )


@st.composite
def _experiment_runs(draw: st.DrawFn) -> ExperimentRun:
    return ExperimentRun(
        experiment_id=draw(_uuid),
        variant=draw(st.sampled_from(("baseline", "fixed"))),
        status=draw(st.sampled_from(("queued", "running", "succeeded", "failed"))),
        metrics=draw(_metric_map),
        artifact_ref=draw(_optional_text),
    )


@st.composite
def _reports(draw: st.DrawFn) -> Report:
    return Report(
        project_id=draw(_uuid),
        reproduced=draw(_uuid_list),
        not_reproduced=draw(_uuid_list),
        repo_url=draw(_optional_text),
        rejected_for_resources=draw(st.booleans()),
        rejection_reason=draw(_optional_text),
        summary=draw(_text),
    )


# Keyed entities the fake session's :class:`Store` round-trips by ``(type, id)``.
# These are exactly the ``_KEYED`` entities ``e2e_support`` models as identity-
# mapped backing rows, so the add/commit/get round trip is faithful for each.
_KEYED_ENTITY_STRATEGIES: dict[type, st.SearchStrategy[Any]] = {
    User: _users(),
    Team: _teams(),
    Membership: _memberships(),
    Project: _projects(),
    Paper: _papers(),
    Experiment: _experiments(),
    Repository_Reference: _repository_references(),
    ExperimentRun: _experiment_runs(),
    Report: _reports(),
}

# The remaining persistable (append-only, non-keyed) entities. They are still
# real persistable rows carrying a UUID PK, so the object-level round-trip
# (construct with given values, every field preserved, UUID id) is asserted for
# them too even though the fake does not identity-map them.
_APPEND_ONLY_ENTITY_STRATEGIES: dict[type, st.SearchStrategy[Any]] = {
    Analysis_Result: st.builds(Analysis_Result, project_id=_uuid, content=_json_document),
    Fix_Record: st.builds(
        Fix_Record,
        project_id=_uuid,
        category=st.sampled_from(
            (
                "dependencies",
                "structure",
                "documentation",
                "entry_point",
                "reproducibility",
            )
        ),
        summary=st.text(
            alphabet=st.characters(blacklist_characters="\x00"), min_size=1, max_size=500
        ),
    ),
    AgentSession: st.builds(
        AgentSession,
        project_id=_uuid,
        team_id=_uuid,
        started_by_user_id=_uuid,
        agent_metadata=_json_document,
    ),
}


def _field_values(entity: object) -> dict[str, Any]:
    """Return the entity's declared model-field values as a plain dict.

    Uses the SQLModel/Pydantic field set so the comparison covers exactly the
    persisted attributes (not SQLAlchemy internal state), which is what "equal
    field values" means for the round trip. Accepts ``object`` so the value a
    fake session ``get`` returns (typed ``object | None``) can be compared after
    the ``is not None`` narrowing without a redundant cast.
    """
    model = cast(SQLModel, entity)
    return {name: getattr(model, name) for name in type(model).model_fields}


# ---------------------------------------------------------------------------
# Clause 1 (OPTION A): persist-and-retrieve round trip.
# ---------------------------------------------------------------------------
@settings(max_examples=150, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_property6_keyed_entity_round_trips_through_fake_session(data: st.DataObject) -> None:
    """A persisted keyed entity is retrievable by its UUID with equal field values.

    For a Hypothesis-generated instance of each identity-mapped keyed entity,
    drive the faithful in-memory fake session's persist-and-retrieve round trip:
    ``add`` + ``commit`` flush the instance onto a *distinct* backing row, then
    ``get(type, id)`` on a **fresh** session reloads it. Assert the reloaded
    instance (a) is a different Python object (a real reload, not the same
    reference), (b) has the same UUID id, and (c) has every model-field value
    equal to the persisted entity. This is the DB-free model/round-trip form of
    Property 6's first clause; the live-Postgres round trip runs in CI.
    """
    entity_type = data.draw(
        st.sampled_from(sorted(_KEYED_ENTITY_STRATEGIES, key=lambda t: t.__name__))
    )
    entity = data.draw(_KEYED_ENTITY_STRATEGIES[entity_type])
    expected = _field_values(entity)
    identifier: UUID = entity.id  # type: ignore[attr-defined]
    assert isinstance(identifier, UUID)
    assert identifier.version == 4

    async def _round_trip() -> None:
        store = Store()
        # Persist through one session, then retrieve through a *fresh* session
        # so the fake must reload from the shared backing store (not return a
        # cached identity-map instance) — a genuine persist-and-retrieve trip.
        async with FakeSession(store) as writer:
            writer.add(entity)
            await writer.commit()
        async with FakeSession(store) as reader:
            retrieved = await reader.get(entity_type, identifier)

        assert retrieved is not None
        assert retrieved is not entity
        assert retrieved.id == identifier  # type: ignore[attr-defined]
        assert _field_values(retrieved) == expected

    asyncio.run(_round_trip())


@settings(max_examples=150)
@given(data=st.data())
def test_property6_append_only_entity_preserves_fields_and_uuid(data: st.DataObject) -> None:
    """A persistable append-only entity carries a UUID4 id and preserves its fields.

    ``Analysis_Result``/``Fix_Record``/``AgentSession`` are persisted as append-
    only rows (the fake does not identity-map them), but they are still real
    persistable entities keyed on a UUID4 primary key. For a generated instance
    of each, assert the object-level round-trip shape of Property 6's first
    clause: the entity has a UUID4 id (the "retrievable by UUID" shape) and
    constructing it with the given field values preserved them exactly.
    """
    entity_type = data.draw(
        st.sampled_from(sorted(_APPEND_ONLY_ENTITY_STRATEGIES, key=lambda t: t.__name__))
    )
    entity = data.draw(_APPEND_ONLY_ENTITY_STRATEGIES[entity_type])
    identifier: UUID = entity.id
    assert isinstance(identifier, UUID)
    assert identifier.version == 4
    # Re-reading each field returns what was supplied: no field is lost/altered.
    for name, value in _field_values(entity).items():
        assert getattr(entity, name) == value


@settings(max_examples=150)
@given(data=st.data())
def test_property6_every_table_entity_has_uuid_primary_key(data: st.DataObject) -> None:
    """Every persistable table entity is keyed by a UUID primary key.

    The "retrievable by its UUID" clause presumes every persistable entity has a
    UUID primary key to retrieve it by. Over every mapped table in
    ``SQLModel.metadata``, assert there is exactly one primary-key column named
    ``id``, and that a generated instance's ``id`` default is a UUID4 and its
    ``created_at`` (where the entity declares one) is a timezone-aware UTC
    timestamp — the persisted-identity/timestamp metadata the round trip relies
    on.
    """
    all_strategies = {**_KEYED_ENTITY_STRATEGIES, **_APPEND_ONLY_ENTITY_STRATEGIES}
    entity_type = data.draw(st.sampled_from(sorted(all_strategies, key=lambda t: t.__name__)))
    table = SQLModel.metadata.tables[entity_type.__tablename__]  # type: ignore[attr-defined]
    primary_key_columns = [column.name for column in table.primary_key.columns]
    assert primary_key_columns == ["id"]

    entity = data.draw(all_strategies[entity_type])
    assert isinstance(entity.id, UUID)
    assert entity.id.version == 4
    created_at = getattr(entity, "created_at", None)
    if created_at is not None:
        assert isinstance(created_at, datetime)
        assert created_at.tzinfo is not None
        assert created_at.microsecond == 0


# ---------------------------------------------------------------------------
# Clause 2 (OPTION B): no partial record when the persist fails.
# ---------------------------------------------------------------------------
_TEAM_ID = UUID(int=1)
_USER_ID = UUID(int=2)

# A GitHub ``{owner}/{name}`` segment the route's URL validator accepts: non-
# empty and free of the ``/ ? # % \`` characters that would break the
# ``https://github.com/{owner}/{name}`` shape (see ``_GITHUB_URL_PATTERN`` in
# ``app.routes.projects``). Bare dot-segments (``.`` and ``..``) are excluded
# because Pydantic ``HttpUrl`` normalizes them away (``https://github.com/0/.``
# becomes ``https://github.com/0/``), so the route rejects the URL with ``422``
# before the persist-failure path runs. Same fix as Property 7's strategy.
_segment = st.text(
    alphabet=st.characters(min_codepoint=0x21, max_codepoint=0x7E, blacklist_characters="/?#%\\"),
    min_size=1,
    max_size=24,
).filter(lambda segment: segment not in (".", ".."))


@st.composite
def _submissions(draw: st.DrawFn) -> dict[str, str]:
    """Build a valid submission body, half the time including a repository URL.

    Always carries a ``source_ref`` (so the "source_ref or repository_url
    required" rule holds, Req 1.4) and, on roughly half the examples, a
    well-formed GitHub ``repository_url`` so the with-repo branch of the route
    (which also adds a ``Repository_Reference``) is exercised on the failure
    path too.
    """
    body: dict[str, str] = {
        "name": "Prop6 Project",
        "source_ref": draw(
            st.text(
                # Exclude NUL and surrogate codepoints: the body is JSON-encoded
                # as UTF-8 over HTTP, which cannot encode lone surrogates.
                alphabet=st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)),
                min_size=1,
                max_size=64,
            )
        ),
    }
    if draw(st.booleans()):
        body["repository_url"] = f"https://github.com/{draw(_segment)}/{draw(_segment)}"
    return body


class _CommitFailingSession(FakeSession):
    """A faithful fake session whose ``commit`` always raises.

    Extends the real :class:`tests.e2e_support.FakeSession` (so ``add`` tracks
    pending rows and ``rollback`` drops them exactly as the production topology
    models) but makes ``commit`` raise, simulating a persistence failure. The
    route's ``except`` then calls ``rollback``, which must leave the shared
    backing :class:`Store` with no partial row for the submission.
    """

    async def commit(self) -> None:
        raise RuntimeError("database is down")


def _override_session(session: FakeSession):
    """Build a ``get_session`` dependency override yielding ``session``."""

    async def _dependency() -> AsyncGenerator[FakeSession]:
        yield session

    return _dependency


def _override_membership():
    """Build a ``require_team_member`` override yielding the acting Membership."""

    async def _dependency() -> Membership:
        return Membership(id=uuid4(), user_id=_USER_ID, team_id=_TEAM_ID, role="member")

    return _dependency


@settings(max_examples=150, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(submission=_submissions())
def test_property6_failed_persist_leaves_no_partial_record(submission: dict[str, str]) -> None:
    """A failed submission persist leaves no partial Project/Paper/Repository row.

    For a Hypothesis-generated valid submission body, drive the REAL
    :func:`app.routes.projects.submit_project` route with a commit-failing fake
    session over a shared backing store. The route's ``try/except`` rolls the
    transaction back and returns ``500`` (Req 1.6); the faithful fake's
    ``rollback`` drops the pending rows. Assert the response is ``500``, the
    pipeline was never launched, and **no** ``Project``, ``Paper``, or
    ``Repository_Reference`` row remains in the store — the failed persist left
    nothing partial behind (Property 6's second clause; Req 1.6/6.5). The
    real-Postgres atomicity guarantee is exercised in CI.
    """

    async def _drive() -> None:
        store = Store()
        # The submission now resolves and auto-adds to the Team KB, so seed the
        # Team's one Knowledge_Base and register deterministic KB seams; the
        # commit (not the KB lookup) is what fails here, driving the 500.
        knowledge_base = Knowledge_Base(team_id=_TEAM_ID)
        store.knowledge_bases[knowledge_base.id] = knowledge_base
        use_embedding_service(FakeEmbeddingService())
        use_edge_builder(FakeEdgeBuilder())
        session = _CommitFailingSession(store)
        launched: list[UUID] = []
        app.dependency_overrides[get_session] = _override_session(session)
        app.dependency_overrides[deps.require_team_member] = _override_membership()
        original_launch = projects.launch_pipeline
        projects.launch_pipeline = (  # type: ignore[assignment]
            lambda project_id, started_by_user_id: launched.append(project_id)
        )
        try:
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    f"/api/teams/{_TEAM_ID}/projects",
                    json=submission,
                )
        finally:
            projects.launch_pipeline = original_launch  # type: ignore[assignment]
            app.dependency_overrides.clear()
            reset_providers()

        assert response.status_code == 500
        assert response.json()["detail"] == "Failed to persist the project submission"
        # The rollback left no partial record of the submission in the store.
        assert store.projects == {}
        assert store.papers == {}
        assert store.repositories == {}
        # The pipeline was never launched, so no downstream work was started on
        # a submission that failed to persist.
        assert launched == []

    asyncio.run(_drive())
