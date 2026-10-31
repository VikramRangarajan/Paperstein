"""The Knowledge Base seams: the :class:`EmbeddingService` and :class:`EdgeBuilder`.

The Knowledge Base is deliberately thin for the hackathon (see design.md). The
backend never computes an embedding or derives a relationship directly: it
reaches both only through these two Protocols (Req 8.3, 8.7, 14.5), substituted
through :mod:`app.pipeline.providers` exactly like the pipeline seams, so the
real providers and the in-test fakes satisfy the same structural contract
without inheritance.

* :class:`EmbeddingService` embeds Paper text into the vector persisted on
  :class:`~app.models.KB_Node.embedding` for semantic search / RAG. The provider
  and model are read from the environment; ``LLM_API_KEY`` is the only place that
  key is relevant (the coding agent uses ``KIRO_API_KEY``), and the default
  provider needs none, so it works when ``LLM_API_KEY`` is absent.
* :class:`EdgeBuilder` derives the :class:`~app.models.KB_Edge` relationships
  between a newly added node and the KB's existing nodes, tagging each edge with
  the matching :data:`~app.models.Relationship` (``"author" | "keyword" |
  "semantic"``). Edges are only emitted on a match (author/keyword) or above a
  similarity threshold (semantic).

Two thin, deterministic default implementations ship here so the KB works with
no network and no pgvector:

* :class:`HashingEmbeddingService` hashes the text's tokens into a fixed-width
  vector. It reads the provider/model names from the environment (unused beyond
  being recorded) and reads ``LLM_API_KEY`` lazily, leaving it unused, so it
  behaves identically whether or not the key is set.
* :class:`SemanticEdgeBuilder` emits ``"semantic"`` edges by cosine similarity of
  the embeddings above a configurable threshold. A :class:`~app.models.KB_Node`
  carries only ``paper_id`` and ``embedding`` (not the Paper's authors or
  keywords), so the thin default drives the one signal the node itself exposes;
  deriving ``"author"`` / ``"keyword"`` edges needs the associated Paper's
  ``extracted_metadata`` and is left to a richer EdgeBuilder (the Protocol and
  the ``"author"`` / ``"keyword"`` relationships support it, so this default can
  be swapped without reshaping the schema).
"""

from __future__ import annotations

import math
import os
from typing import Protocol, runtime_checkable

from app.models import KB_Edge, KB_Node

DEFAULT_EMBEDDING_DIM = 16
"""The fixed width of the default hashing embedding's vectors."""

DEFAULT_SEMANTIC_THRESHOLD = 0.5
"""The default cosine-similarity threshold above which a ``"semantic"`` edge is emitted."""


@runtime_checkable
class EmbeddingService(Protocol):
    """The embeddings seam: text in, a dense vector out (Req 8.7, 14.5).

    Provider and model are read from the environment by the implementation.
    ``LLM_API_KEY`` is only relevant to this seam and may be unused when the
    chosen provider needs no key; it is never used elsewhere in the system.
    """

    async def embed(self, text: str) -> list[float]:
        """Return the embedding vector for ``text``."""
        ...


@runtime_checkable
class EdgeBuilder(Protocol):
    """The relationship seam: derive a new node's edges to existing nodes (Req 14.5).

    Called at the moment a Paper is added to a KB: ``node`` is the freshly added
    :class:`~app.models.KB_Node` and ``existing`` are the KB's current nodes. The
    implementation returns the candidate :class:`~app.models.KB_Edge` rows to
    persist — one per matching signal (``"author"`` / ``"keyword"``) or per pair
    whose similarity clears the threshold (``"semantic"``).
    """

    async def candidate_edges(self, node: KB_Node, existing: list[KB_Node]) -> list[KB_Edge]:
        """Return the candidate edges from ``node`` to the matching ``existing`` nodes."""
        ...


def _tokenize(text: str) -> list[str]:
    """Split ``text`` into lowercase alphanumeric tokens.

    Non-alphanumeric characters separate tokens; empty tokens are dropped. The
    split is deterministic so the same text always yields the same tokens.
    """
    tokens: list[str] = []
    current: list[str] = []
    for char in text.lower():
        if char.isalnum():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


class HashingEmbeddingService:
    """A deterministic, network-free default :class:`EmbeddingService`.

    Each token is hashed into one of ``dim`` buckets and the per-bucket counts
    form the raw vector, which is L2-normalised so cosine similarity is just the
    dot product. The same text always maps to the same vector, so tests need no
    model provider and no pgvector. The provider/model names are read from the
    environment (``KB_EMBEDDING_PROVIDER`` / ``KB_EMBEDDING_MODEL``) and recorded
    for parity with a real provider, and ``LLM_API_KEY`` is read lazily and left
    unused, so the default works whether or not the key is set.
    """

    def __init__(self, dim: int = DEFAULT_EMBEDDING_DIM) -> None:
        self.dim = dim
        self.provider = os.environ.get("KB_EMBEDDING_PROVIDER", "hashing")
        self.model = os.environ.get("KB_EMBEDDING_MODEL", "default")

    async def embed(self, text: str) -> list[float]:
        """Return the L2-normalised hashed bag-of-tokens vector for ``text``.

        Reads ``LLM_API_KEY`` lazily (it is unused by this default, so an absent
        key is fine), buckets each token by a stable hash, counts per bucket, and
        normalises. An empty / token-free text yields an all-zero vector of the
        configured dimension.
        """
        # ``LLM_API_KEY`` is only relevant to the embeddings seam; the hashing
        # default needs no key, so it is read lazily and intentionally unused.
        _api_key = os.environ.get("LLM_API_KEY")
        counts = [0.0] * self.dim
        for token in _tokenize(text):
            bucket = int.from_bytes(token.encode("utf-8"), "little") % self.dim
            counts[bucket] += 1.0
        norm = math.sqrt(sum(value * value for value in counts))
        if norm == 0.0:
            return counts
        return [value / norm for value in counts]


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    """Return the cosine similarity of two equal-length vectors.

    Returns ``0.0`` when either vector has zero magnitude (an empty-text
    embedding), so an all-zero node never spuriously matches.
    """
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


class SemanticEdgeBuilder:
    """A deterministic, network-free default :class:`EdgeBuilder`.

    Emits one ``"semantic"`` :class:`~app.models.KB_Edge` from ``node`` to each
    existing node whose embedding cosine similarity clears ``threshold``, with
    the similarity recorded as the edge ``weight``. Operates purely on the
    embeddings already on the nodes, so it needs no pgvector and no live DB. The
    Paper-metadata-driven ``"author"`` / ``"keyword"`` signals are out of scope
    for this thin default because a :class:`~app.models.KB_Node` does not carry
    that data; a richer EdgeBuilder can add them behind the same Protocol.
    """

    def __init__(self, threshold: float = DEFAULT_SEMANTIC_THRESHOLD) -> None:
        self.threshold = threshold

    async def candidate_edges(self, node: KB_Node, existing: list[KB_Node]) -> list[KB_Edge]:
        """Return a ``"semantic"`` edge to each existing node above ``threshold``.

        Nodes in a different Knowledge Base, and ``node`` compared against
        itself, are skipped. The edge ``weight`` is the cosine similarity.
        """
        edges: list[KB_Edge] = []
        for other in existing:
            if other.id == node.id:
                continue
            if other.knowledge_base_id != node.knowledge_base_id:
                continue
            similarity = _cosine_similarity(node.embedding, other.embedding)
            if similarity > self.threshold:
                edges.append(
                    KB_Edge(
                        knowledge_base_id=node.knowledge_base_id,
                        src_node_id=node.id,
                        dst_node_id=other.id,
                        relationship="semantic",
                        weight=similarity,
                    )
                )
        return edges
