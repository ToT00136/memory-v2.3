"""Operation contracts. No Store import, host discovery, or implicit delegation.

Storage owns connection/lifecycle and supplies explicit capabilities. Algorithms
consume these immutable ports and may also be exercised with independent fakes.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


class Cursor(Protocol):
    rowcount: int
    def fetchone(self) -> Any: ...
    def fetchall(self) -> list: ...
    def __iter__(self): ...


class Connection(Protocol):
    in_transaction: bool
    def execute(self, sql: str, parameters=()) -> Cursor: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class Mutex(Protocol):
    def __enter__(self): ...
    def __exit__(self, *error): ...


class Inertia(Protocol):
    def load(self, ids: list[str]) -> dict: ...
    def decay(self, memory_id, age, half_life, *, stable, loaded) -> float: ...
    def reinforcement_admission(self, account, chat, memory_id, *, subject_id, perspective) -> dict: ...


class Journal(Protocol):
    def validate_commit_in_transaction(self, body: dict): ...
    def mark_stored_in_transaction(self, account, chat, request_id, generation): ...


@dataclass(frozen=True, slots=True)
class ReadPort:
    connection: Connection
    mutex: Mutex
    scope: Callable[[dict], tuple[str, str]]
    perspective: Callable[[dict], str]
    generation: Callable[[str, str], int]
    query_vector: Callable[[str], tuple]
    sources: Callable[[str, str, list, str], dict]
    source_references: Callable[..., list]
    clock: Callable[[], int]
    vector_cache: dict
    has_fts: bool
    embedder: object | None
    semantic_threshold: float
    half_life_days: float
    max_limit: int
    authorize: Callable[[str, str, str, dict], None] = field(kw_only=True)
    inertia: Inertia | None = None


@dataclass(frozen=True)
class WriteLimits:
    kinds: frozenset[str]
    content_min: int
    content_max: int
    items: int


@dataclass(frozen=True)
class WritePort:
    connection: Connection
    mutex: Mutex
    limits: WriteLimits
    scope: Callable[[dict], tuple[str, str]]
    perspective: Callable[[dict], str]
    validate_sources: Callable[[dict], tuple]
    preflight: Callable[..., dict | None]
    encode_passages: Callable[[list[str]], tuple]
    begin_write: Callable[[], None]
    generation: Callable[[str, str], int]
    request_receipt: Callable[..., Any]
    authorize: Callable[..., None]
    physical_owner: Callable[[str, str], str]
    cited_records: Callable[..., list]
    ensure_acyclic: Callable[[str, str], None]
    record_support: Callable[..., None]
    insert_emotion: Callable[..., None]
    refresh_claims: Callable[..., None]
    sync_growth: Callable[..., None]
    clock: Callable[[], int]
    new_id: Callable[[], str]
    vector_cache: dict
    has_fts: bool
    journal: Journal | None = None
