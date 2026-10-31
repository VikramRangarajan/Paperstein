"""The coding-agent seam: the :class:`AgentRunner` Protocol and its shared types.

The coding agent (Kiro CLI headless, Task 20) owns *all* paper analysis and all
repository/git work. The backend never calls the agent directly: it reaches it
only through the :class:`AgentRunner` Protocol (Req 8.1), so the real
``KiroCliAgentRunner`` and the in-test fakes (Task 13.2) both satisfy the same
structural contract without inheritance.

A single :meth:`AgentRunner.run` call drives the whole agent chain — analyze the
paper, acquire a repository, and report fixes — under one end-to-end
agent-pipeline budget, and returns a single :class:`AgentResult`. That result is
a tagged shape that represents every outcome the agent can report:

* **Success** (Req 8.8): an :class:`AnalysisResultInput` (the structured analysis
  content), the acquired ``repo_url``, the extracted :class:`ExperimentSpec`
  list, and the reported :class:`FixRecordInput` list, with both
  ``rejection_reason`` and ``error`` unset.
* **Rejection** (Req 8.9): a capability gap for this CPU-only demo deployment
  (needs a GPU, too much memory/time) carried as ``rejection_reason`` and *no*
  partial analysis.
* **Error** (Req 8.9): any other failure to complete, carried as ``error`` and
  *no* partial analysis.

The ``*Input`` models are the agent-facing shapes the orchestrator (Task 15)
later persists into the corresponding :mod:`app.models` SQLModel entities
(:class:`~app.models.Analysis_Result`, :class:`~app.models.Repository_Reference`,
:class:`~app.models.Experiment`, :class:`~app.models.Fix_Record`); defining them
here keeps the seam independent of the ORM and lets the agent report structured
data without a database. Concrete Docker/Kiro behavior lives in Task 20, never
here.
"""

from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel

from app.models import FixCategory


class AnalysisResultInput(BaseModel):
    """The structured analysis the agent extracts from the paper (step 1).

    ``content`` mirrors the JSONB document persisted on
    :class:`~app.models.Analysis_Result.content`: an arbitrary mapping
    conforming to the analysis schema. The orchestrator persists exactly one
    :class:`~app.models.Analysis_Result` from a successful run and persists
    *none* when the agent returns a rejection or an error (Req 8.9).
    """

    content: dict[str, Any]


class RepositoryReferenceInput(BaseModel):
    """The source repository the agent acted on, when there was one (step 2).

    Mirrors :class:`~app.models.Repository_Reference`: the ``host_url`` plus the
    ``owner``/``name`` pair identifying the repo. It is ``None`` on the
    :class:`AgentResult` when the agent scaffolded a brand-new repository with no
    upstream source.
    """

    host_url: str
    owner: str
    name: str


class ExperimentSpec(BaseModel):
    """One paper-declared experiment the agent extracted from the analysis.

    Mirrors the agent-reported fields of :class:`~app.models.Experiment`: the
    human ``name``, the paper's ``number`` for it, its ``hyperparameters`` map,
    and ``config_found`` recording whether a matching repo config was located.
    The orchestrator persists one :class:`~app.models.Experiment` per spec.
    """

    name: str
    number: int
    hyperparameters: dict[str, Any] = {}
    config_found: bool = False


class FixRecordInput(BaseModel):
    """One fix the agent reports it applied to the repository (step 3).

    Mirrors the agent-reported fields of :class:`~app.models.Fix_Record`: a
    ``category`` drawn from :data:`~app.models.FixCategory` and a non-empty
    ``summary`` of at most 500 characters. The orchestrator persists one
    :class:`~app.models.Fix_Record` per reported fix.
    """

    category: FixCategory
    summary: str


class AgentContext(BaseModel):
    """The inputs the backend hands the agent for one run.

    Carries the Project id, the paper ``source_ref`` to analyze, the per-project
    MCP token the agent presents to ``POST /api/internal/experiments`` (Req
    17.1), and the ``mount_path`` the agent works in inside its container. The
    agent authenticates with ``KIRO_API_KEY`` and uses ``GITHUB_TOKEN`` for all
    ``gh``/``git`` operations; those are environment inputs to the runtime, not
    fields on the context.
    """

    project_id: UUID
    paper_source_ref: str
    agent_token: str
    mount_path: str


class AgentResult(BaseModel):
    """The single structured outcome of one :meth:`AgentRunner.run` call.

    A tagged shape covering all three outcomes (Req 8.8, 8.9). On **success**
    ``analysis``, ``repo_url``, ``experiments`` and ``fix_records`` carry the
    reported data and both ``rejection_reason`` and ``error`` are ``None``. On a
    **rejection** (capability gap) ``rejection_reason`` is set; on any other
    **error** ``error`` is set. In both failure cases ``analysis`` is ``None``
    so no partial :class:`~app.models.Analysis_Result` is ever persisted
    (Req 8.9), and ``repo_url`` is ``None`` because the chain did not complete.

    :meth:`succeeded` is the single predicate the orchestrator uses to branch:
    it is a pure check that the run both carries an analysis and reports no
    failure, so success and the two failure variants never overlap.
    """

    analysis: AnalysisResultInput | None = None
    repo_url: str | None = None
    repository_reference: RepositoryReferenceInput | None = None
    experiments: list[ExperimentSpec] = []
    fix_records: list[FixRecordInput] = []
    rejection_reason: str | None = None
    error: str | None = None

    def succeeded(self) -> bool:
        """Return whether this result is a completed success.

        ``True`` only when an ``analysis`` is present and neither a
        ``rejection_reason`` nor an ``error`` is set. Pure: reads its own fields
        only. The orchestrator persists the analysis/experiments/fix-records
        exactly when this is ``True`` and otherwise moves the Project to
        ``rejected`` (when ``rejection_reason`` is set) or ``failed``.
        """
        return self.analysis is not None and self.rejection_reason is None and self.error is None


@runtime_checkable
class AgentRunner(Protocol):
    """The sole interface through which the backend accesses the coding agent.

    Structural (``@runtime_checkable``) so the real ``KiroCliAgentRunner``
    (Task 20) and the in-test fakes (Task 13.2) both satisfy it without
    inheritance, and tests can assert conformance with ``isinstance``. The
    backend accesses the agent *only* through this Protocol (Req 8.1).
    """

    async def run(self, ctx: AgentContext) -> AgentResult:
        """Drive one end-to-end agent run for ``ctx`` and return its outcome.

        Performs the whole agent chain (analyze → acquire repo → fix) under the
        single agent-pipeline budget and returns one :class:`AgentResult`
        describing the success, rejection, or error outcome (Req 8.8, 8.9).
        """
        ...  # pragma: no cover
