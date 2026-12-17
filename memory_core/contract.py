"""Trusted storage contract selection, never selectable by a request body."""
from dataclasses import dataclass
from core.contracts import SCHEMA, LIMITS, WIRE


@dataclass(frozen=True)
class V2Contract:
    kinds: frozenset = frozenset(SCHEMA['$defs']['Kind']['enum'])
    content_min: int = SCHEMA['$defs']['MemoryItem']['properties']['content']['minLength']
    query_max: int = SCHEMA['$defs']['Recall']['properties']['query']['maxLength']
    source_ref_min: int = SCHEMA['$defs']['MemoryItem']['properties']['sourceRefs']['minItems']
    source_ref_max: int = SCHEMA['$defs']['MemoryItem']['properties']['sourceRefs']['maxItems']
    content_max: int = LIMITS['contentChars']
    remember_items: int = LIMITS['rememberItems']
    source_records: int = LIMITS['sourceRecords']
    source_record_max: int = LIMITS['sourceRecordChars']
    source_record_budget: int = LIMITS['sourceRecordBudgetChars']
    assertion_kinds: frozenset = frozenset(WIRE['assertionKinds'])
