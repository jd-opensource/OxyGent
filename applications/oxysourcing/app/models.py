# Pydantic data models for API request/response and domain objects.
# See README.md (Architecture) for field semantics and design rationale.
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, field_validator


def _coerce_optional_str(v: Any) -> str | None:
    """Accept ints/floats/None as id values and coerce to string.

    JSON files often have integer ids (e.g. {"id": 5016}); we accept those
    and stringify to keep authoring loose.
    """
    if v is None:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        # bool is a subclass of int — guard against accidental True/False ids.
        return str(v).lower()
    if isinstance(v, (int, float)):
        return str(v)
    return str(v)


class Resource(BaseModel):
    id: str
    name: str
    descriptors: list[str]
    test_queries: list[str] = []
    candidates: list[str] = []
    content: str
    notes: str = ""
    tags: list[str] = []
    recall_count: int = 0
    descriptor_recall_counts: dict[str, int] = {}
    custom: dict[str, Any] = {}
    created_at: str
    updated_at: str


class ResourceCreate(BaseModel):
    id: str | None = None  # optional — if omitted, the server generates a UUID
    name: str
    descriptors: list[str]
    test_queries: list[str] = []
    candidates: list[str] = []
    content: str
    notes: str = ""
    tags: list[str] = []
    custom: dict[str, Any] = {}

    @field_validator("id", mode="before")
    @classmethod
    def _id_to_str(cls, v):
        return _coerce_optional_str(v)


class ResourceUpdate(BaseModel):
    name: str | None = None
    descriptors: list[str] | None = None
    test_queries: list[str] | None = None
    candidates: list[str] | None = None
    content: str | None = None
    notes: str | None = None
    tags: list[str] | None = None
    custom: dict[str, Any] | None = None


class DescriptorsAdd(BaseModel):
    descriptors: list[str]


class BatchTagsRequest(BaseModel):
    resource_ids: list[str]
    add_tags: list[str] = []
    remove_tags: list[str] = []


class ABTestRequest(BaseModel):
    candidate_descriptors: list[str] | None = None
    top_n: int = 5


class TestQueriesAdd(BaseModel):
    test_queries: list[str]


class ConvertIndex(BaseModel):
    index: int


class GenerateCandidatesRequest(BaseModel):
    content: str
    notes: str = ""
    existing_descriptors: list[str] = []
    existing_test_queries: list[str] = []
    count: int = 10


class RecallRequest(BaseModel):
    query: str
    top_k: int = 5
    filter_expression: str | None = None  # optional ad-hoc filter (overrides endpoint)
    params: dict[str, Any] | None = None  # values for `{{name}}` placeholders in the filter


class RecallResult(BaseModel):
    resource: Resource
    score: float
    matched_descriptor: str


class RecallResponse(BaseModel):
    query: str
    results: list[RecallResult]


class PaginatedResources(BaseModel):
    items: list[Resource]
    total: int
    page: int
    page_size: int


class NearestKeyResult(BaseModel):
    resource_id: str
    resource_name: str
    descriptor: str
    score: float


class NearestKeysResponse(BaseModel):
    query: str
    results: list[NearestKeyResult]


class EvalRequest(BaseModel):
    top_n: int = 5
    note: str = ""
    # M5: top1-score above this on a negative query counts as a false positive.
    # 0.65 is a reasonable default for cosine — well below "confident"
    # routing thresholds, but high enough that random noise doesn't trip it.
    fp_threshold: float = 0.65


class EvalCaseResult(BaseModel):
    resource_id: str
    resource_descriptors: list[str]
    test_query: str
    hit: bool
    rank: int | None = None
    top_results: list[RecallResult]
    # M5: per-query weight pulled from test_metadata (default 1).
    # Lets weighted metrics be recomputed client-side without re-running eval.
    weight: int = 1


class NegativeEvalCase(BaseModel):
    """A query the human marked as 'no resource matches'.

    We run it through recall and check whether the system *would* route
    it to something. A high top1 score on a negative query is a false
    positive — the routing is overconfident on a query it shouldn't
    answer at all.
    """
    test_query: str
    top1_score: float | None = None
    top1_resource_id: str | None = None
    top1_resource_name: str | None = None
    is_false_positive: bool = False        # top1_score >= fp_threshold
    weight: int = 1


class EvalResponse(BaseModel):
    top_n: int
    total_queries: int
    recall_at_n: float
    mrr_at_n: float
    failed_cases: list[EvalCaseResult]
    passed_cases: list[EvalCaseResult]
    # ----- M5 fields (all optional; default to None / empty for back-compat with
    # eval history that pre-dates these features) -----
    # Weighted metrics: each case contributes its `weight` rather than 1.
    # When no weights are stamped, weighted metrics equal the unweighted ones.
    weighted_recall_at_n: float | None = None
    weighted_mrr_at_n: float | None = None
    total_weighted: int | None = None
    # Negative-query results: a query the human marked as having no GT
    # match should NOT be confidently routed. We measure how often the
    # system would route it (top1 score >= fp_threshold).
    negative_cases: list[NegativeEvalCase] = []
    fp_threshold: float | None = None
    fp_rate: float | None = None
    weighted_fp_rate: float | None = None


class VectorPoint(BaseModel):
    x: float
    y: float
    z: float | None = None
    resource_id: str
    descriptor: str
    vec_type: str
    tags: list[str]


class VisualizationResponse(BaseModel):
    points: list[VectorPoint]
    dimensions: int


class Pool(BaseModel):
    id: str
    name: str
    vector_backend: str
    embedding_backend: str
    embedding_model: str
    custom_fields: list["PoolField"] = []
    created_at: str


class PoolField(BaseModel):
    """A custom metadata field attached to every resource in a pool.

    Defined when the pool is created and immutable afterwards. Used at recall
    time as filter targets (e.g. region == 'cn', priority >= 5).
    """
    key: str            # programmatic name, used in filter expressions
    label: str = ""     # display label (defaults to key)
    type: str = "string"  # one of: string, number, bool, tags
    required: bool = False
    default: Any = None
    description: str = ""


class PoolCreate(BaseModel):
    name: str
    vector_backend: str = "vearch"
    embedding_backend: str = "triton"
    embedding_model: str = ""
    custom_fields: list[PoolField] = []


class RecallEndpoint(BaseModel):
    """A named recall endpoint backed by a filter expression.

    The default endpoint (id = "default") exists implicitly and applies no filter;
    custom endpoints layer a filter expression on top of vector recall. The
    expression is evaluated by a whitelisted AST evaluator (see app.filter_eval).
    """
    id: str
    pool_id: str
    name: str
    description: str = ""
    filter_expression: str = ""
    default_top_k: int = 5
    created_at: str
    updated_at: str


class RecallEndpointCreate(BaseModel):
    name: str
    description: str = ""
    filter_expression: str = ""
    default_top_k: int = 5


class RecallEndpointUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    filter_expression: str | None = None
    default_top_k: int | None = None


# Allow forward refs (PoolField referenced before definition).
Pool.model_rebuild()
