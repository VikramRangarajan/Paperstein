"""Tests for the Knowledge Base seams: Protocols, default impls, fakes, registry.

These tests never open a live database, call a model provider, or touch
pgvector. :class:`~app.models.KB_Node` / :class:`~app.models.KB_Edge` are
constructed purely in memory (instantiating a SQLModel does not touch a DB — only
``session.add`` + ``commit`` would), so the ``Vector`` embedding column is never
persisted, matching the CI constraint that its Postgres has no pgvector.

They assert that the in-test fakes (:mod:`tests.fakes`) and the thin default
implementations satisfy the seam Protocols, that the default embedding is
deterministic and fixed-width, that the default edge builder emits the expected
``"semantic"`` edges, and that the substitution seam in
:mod:`app.pipeline.providers` overrides, restores, and resets the KB seams.
"""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest

from app.embeddings import (
    DEFAULT_EMBEDDING_DIM,
    EdgeBuilder,
    EmbeddingService,
    HashingEmbeddingService,
    SemanticEdgeBuilder,
)
from app.models import KB_Edge, KB_Node
from app.pipeline import providers
from tests.fakes import FakeEdgeBuilder, FakeEmbeddingService


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _clean_providers() -> Iterator[None]:
    """Reset the provider registry before and after every test."""
    providers.reset_providers()
    yield
    providers.reset_providers()


def _node(embedding: list[float], *, kb_id: UUID, node_id: UUID | None = None) -> KB_Node:
    """Build an in-memory :class:`KB_Node` (never persisted; no pgvector)."""
    return KB_Node(
        id=node_id if node_id is not None else uuid4(),
        knowledge_base_id=kb_id,
        paper_id=uuid4(),
        embedding=embedding,
    )


# --- Protocol conformance ---------------------------------------------------


def test_fakes_satisfy_their_protocols() -> None:
    assert isinstance(FakeEmbeddingService(), EmbeddingService)
    assert isinstance(FakeEdgeBuilder(), EdgeBuilder)


def test_defaults_satisfy_their_protocols() -> None:
    assert isinstance(HashingEmbeddingService(), EmbeddingService)
    assert isinstance(SemanticEdgeBuilder(), EdgeBuilder)


# --- HashingEmbeddingService (default) --------------------------------------


@pytest.mark.anyio
async def test_hashing_embedding_is_deterministic_and_fixed_width() -> None:
    service = HashingEmbeddingService()

    first = await service.embed("Attention is all you need")
    second = await service.embed("Attention is all you need")

    # Same text -> same vector, of the fixed configured dimension.
    assert first == second
    assert len(first) == DEFAULT_EMBEDDING_DIM
    # A non-empty text yields a non-zero (unit-normalised) vector.
    assert any(value != 0.0 for value in first)
    assert pytest.approx(sum(value * value for value in first)) == 1.0


@pytest.mark.anyio
async def test_hashing_embedding_distinguishes_texts() -> None:
    service = HashingEmbeddingService()

    assert await service.embed("graph neural networks") != await service.embed("linear regression")


@pytest.mark.anyio
async def test_hashing_embedding_empty_text_is_zero_vector() -> None:
    service = HashingEmbeddingService(dim=4)

    # No tokens -> an all-zero vector of the configured width (norm guard branch).
    assert await service.embed("   !!!   ") == [0.0, 0.0, 0.0, 0.0]


@pytest.mark.anyio
async def test_hashing_embedding_ignores_llm_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    service = HashingEmbeddingService()

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    without_key = await service.embed("reproducibility")
    monkeypatch.setenv("LLM_API_KEY", "unused-secret")
    with_key = await service.embed("reproducibility")

    # LLM_API_KEY is read lazily and unused by the default: identical results.
    assert without_key == with_key


def test_hashing_embedding_reads_provider_and_model_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KB_EMBEDDING_PROVIDER", "openai")
    monkeypatch.setenv("KB_EMBEDDING_MODEL", "text-embedding-3-small")

    service = HashingEmbeddingService()

    assert service.provider == "openai"
    assert service.model == "text-embedding-3-small"


def test_hashing_embedding_provider_and_model_default_without_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KB_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("KB_EMBEDDING_MODEL", raising=False)

    service = HashingEmbeddingService()

    assert service.provider == "hashing"
    assert service.model == "default"


# --- SemanticEdgeBuilder (default) ------------------------------------------


@pytest.mark.anyio
async def test_semantic_edge_builder_emits_edge_above_threshold() -> None:
    kb_id = uuid4()
    builder = SemanticEdgeBuilder(threshold=0.5)
    node = _node([1.0, 0.0, 0.0], kb_id=kb_id)
    similar = _node([1.0, 0.0, 0.0], kb_id=kb_id)
    orthogonal = _node([0.0, 1.0, 0.0], kb_id=kb_id)

    edges = await builder.candidate_edges(node, [similar, orthogonal])

    # Only the parallel vector clears the threshold; it is a semantic edge whose
    # weight is the cosine similarity (1.0 for identical directions).
    assert len(edges) == 1
    edge = edges[0]
    assert edge.relationship == "semantic"
    assert edge.src_node_id == node.id
    assert edge.dst_node_id == similar.id
    assert edge.knowledge_base_id == kb_id
    assert edge.weight == pytest.approx(1.0)


@pytest.mark.anyio
async def test_semantic_edge_builder_skips_self_and_other_kbs() -> None:
    kb_id = uuid4()
    other_kb_id = uuid4()
    builder = SemanticEdgeBuilder(threshold=0.5)
    node = _node([1.0, 0.0], kb_id=kb_id)
    # Same id as ``node`` -> self comparison skipped.
    itself = _node([1.0, 0.0], kb_id=kb_id, node_id=node.id)
    # Identical direction but a different KB -> skipped.
    foreign = _node([1.0, 0.0], kb_id=other_kb_id)

    assert await builder.candidate_edges(node, [itself, foreign]) == []


@pytest.mark.anyio
async def test_semantic_edge_builder_zero_vector_never_matches() -> None:
    kb_id = uuid4()
    builder = SemanticEdgeBuilder(threshold=0.5)
    zero_node = _node([0.0, 0.0], kb_id=kb_id)
    other = _node([1.0, 1.0], kb_id=kb_id)

    # A zero-magnitude embedding yields similarity 0.0, below any threshold.
    assert await builder.candidate_edges(zero_node, [other]) == []


# --- FakeEmbeddingService / FakeEdgeBuilder ---------------------------------


@pytest.mark.anyio
async def test_fake_embedding_is_deterministic_and_records_calls() -> None:
    service = FakeEmbeddingService(dim=4)

    first = await service.embed("paper")
    second = await service.embed("paper")

    assert first == second
    assert len(first) == 4
    assert service.texts == ["paper", "paper"]


@pytest.mark.anyio
async def test_fake_edge_builder_returns_canned_edges_and_records_calls() -> None:
    kb_id = uuid4()
    node = _node([1.0], kb_id=kb_id)
    existing = [_node([1.0], kb_id=kb_id)]
    canned = KB_Edge(
        knowledge_base_id=kb_id,
        src_node_id=node.id,
        dst_node_id=existing[0].id,
        relationship="author",
    )
    builder = FakeEdgeBuilder(edges=[canned])

    edges = await builder.candidate_edges(node, existing)

    assert edges == [canned]
    assert builder.calls == [(node, existing)]


@pytest.mark.anyio
async def test_fake_edge_builder_defaults_to_no_edges() -> None:
    builder = FakeEdgeBuilder()
    node = _node([1.0], kb_id=uuid4())

    assert await builder.candidate_edges(node, []) == []
    assert builder.edges == []


# --- Provider substitution seam ---------------------------------------------


def test_kb_providers_raise_when_unregistered() -> None:
    with pytest.raises(LookupError, match="embedding_service"):
        providers.get_embedding_service()
    with pytest.raises(LookupError, match="edge_builder"):
        providers.get_edge_builder()


def test_use_embedding_service_overrides_and_restores() -> None:
    fake = FakeEmbeddingService()
    restore = providers.use_embedding_service(fake)
    assert providers.get_embedding_service() is fake
    restore()
    with pytest.raises(LookupError):
        providers.get_embedding_service()


def test_use_edge_builder_overrides_and_restores() -> None:
    fake = FakeEdgeBuilder()
    restore = providers.use_edge_builder(fake)
    assert providers.get_edge_builder() is fake
    restore()
    with pytest.raises(LookupError):
        providers.get_edge_builder()


def test_nested_embedding_override_restores_previous_not_unregistered() -> None:
    first = FakeEmbeddingService()
    second = FakeEmbeddingService()
    restore_first = providers.use_embedding_service(first)
    restore_second = providers.use_embedding_service(second)
    assert providers.get_embedding_service() is second
    restore_second()
    assert providers.get_embedding_service() is first
    restore_first()
    with pytest.raises(LookupError):
        providers.get_embedding_service()


def test_nested_edge_builder_override_restores_previous_not_unregistered() -> None:
    first = FakeEdgeBuilder()
    second = FakeEdgeBuilder()
    restore_first = providers.use_edge_builder(first)
    restore_second = providers.use_edge_builder(second)
    assert providers.get_edge_builder() is second
    restore_second()
    assert providers.get_edge_builder() is first
    restore_first()
    with pytest.raises(LookupError):
        providers.get_edge_builder()


def test_reset_providers_clears_kb_overrides() -> None:
    providers.use_embedding_service(FakeEmbeddingService())
    providers.use_edge_builder(FakeEdgeBuilder())

    providers.reset_providers()

    for getter in (providers.get_embedding_service, providers.get_edge_builder):
        with pytest.raises(LookupError):
            getter()
