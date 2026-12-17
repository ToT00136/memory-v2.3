"""Capture bounded retrieval ID traces from unchanged in-repo HTTP/unit suites.

Run before and after D instrumentation with the same Python executable. The
trace stores synthetic test identifiers and result IDs, never source text,
credentials, request bodies, or model prompts. It is a comparison aid, not a
production diagnostics endpoint and not a benchmark.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import random
import sys
import threading
import unittest
import uuid
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TRACE = []
TRACE_LOCK = threading.Lock()
ACTIVE_TEST = {"id": None}
COUNTERS = {}


def append(event):
    with TRACE_LOCK:
        ACTIVE_TEST_ID = ACTIVE_TEST["id"]
        route = event.get("route", "")
        key = (ACTIVE_TEST_ID, route)
        COUNTERS[key] = COUNTERS.get(key, 0) + 1
        event["test"] = ACTIVE_TEST_ID
        event["route"] = route
        event["ordinal"] = COUNTERS[key]
        TRACE.append(event)


def identifiers(items):
    return [item["id"] for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), str)]


def install_capture():
    """Wrap existing pure/test boundaries without editing implementation files."""
    from core.memory import AssociationRecall
    from services.MemoryService import Handler
    from core.memory.MemoryStore import MemoryStore

    expand = AssociationRecall.expand_associations

    def traced_expand(store, body, *args, **kwargs):
        result = expand(store, body, *args, **kwargs)
        links = result.get("links", []) if isinstance(result, dict) else []
        append({
            "kind": "association_expansion",
            "route": "AssociationRecall.expand_associations",
            "status": "stale" if result.get("stale") else "ok",
            "seedIds": list(body.get("memoryIds", [])),
            "itemIds": identifiers(result.get("items", [])),
            "links": [{"seedId": link.get("seedId"),
                       "memoryId": link.get("memoryId"),
                       "linkType": link.get("linkType")}
                      for link in links if isinstance(link, dict)],
            "rowsRead": result.get("rowsRead", result.get("scanned")),
        })
        return result

    AssociationRecall.expand_associations = traced_expand

    def traced_wormhole(store, body, limit=2):
        return traced_expand(store, body, limit=limit)

    # The compatibility shim binds the function at import time; patch both
    # names so the unchanged legacy test module still reaches the same boundary.
    wormhole = importlib.import_module("core.memory.WormholeRecall")
    wormhole.expand_wormhole = traced_wormhole

    original_send_json = Handler.send_json

    def traced_send_json(self, status, data):
        if isinstance(data, dict):
            route = urlsplit(getattr(self, "path", "")).path
            if route in {"/recall", "/v1/recall", "/emotion-history"}:
                event = {
                    "kind": "http_response",
                    "route": route,
                    "status": int(status),
                    "resultStatus": "stale" if data.get("stale") else
                                   "error" if data.get("ok") is False else "ok",
                    "itemIds": identifiers(data.get("items", [])),
                    "emotionHistoryIds": [item.get("memoryId") for item in data.get("items", [])
                                          if isinstance(item, dict) and isinstance(item.get("memoryId"), str)],
                    "associationLinks": [{"seedId": link.get("seedId"),
                                          "memoryId": link.get("memoryId"),
                                          "linkType": link.get("linkType")}
                                         for link in data.get("associationLinks", data.get("wormholeLinks", []))
                                         if isinstance(link, dict)],
                }
                diagnostics = data.get("diagnostics")
                if isinstance(diagnostics, dict):
                    event["diagnostics"] = diagnostics
                append(event)
        return original_send_json(self, status, data)

    Handler.send_json = traced_send_json

    original_recall = MemoryStore.recall

    def traced_store_recall(store, body):
        result = original_recall(store, body)
        items = result.get("items", []) if isinstance(result, dict) else []
        append({
            "kind": "store_recall_candidates",
            "route": "MemoryStore.recall",
            "status": "stale" if result.get("stale") else "ok",
            "itemIds": identifiers(items),
            "generation": result.get("generation"),
        })
        return result

    MemoryStore.recall = traced_store_recall


def main():
    # Stable data and stable fact UUIDs make ordered ID traces comparable.
    # The tests' assertions and production files are left untouched.
    random.seed(20261027)
    uuid_counter = iter(range(1, 1_000_000))
    original_uuid4 = uuid.uuid4

    def deterministic_uuid4():
        return uuid.UUID(int=next(uuid_counter), version=4)

    uuid.uuid4 = deterministic_uuid4
    original_run = unittest.TestCase.run

    def traced_run(test, result=None):
        ACTIVE_TEST["id"] = test.id()
        try:
            return original_run(test, result)
        finally:
            ACTIVE_TEST["id"] = None

    unittest.TestCase.run = traced_run
    try:
        install_capture()
        modules = []
        for name in ("test_memory_v4_api", "test_wormhole_recall", "test_affective_api"):
            path = ROOT / "tests" / (name + ".py")
            spec = importlib.util.spec_from_file_location("capture_" + name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            modules.append(module)
        suite = unittest.TestSuite()
        loader = unittest.defaultTestLoader
        for module in modules:
            suite.addTests(loader.loadTestsFromModule(module))
        stream = __import__("io").StringIO()
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        print(stream.getvalue(), file=sys.stderr, end="")
        payload = {
            "format": "retrieval-id-trace-v1",
            "provenance": "unchanged local unittest suites; deterministic synthetic UUIDs",
            "scope": "service/store returned candidates, not downstream Node prompt injection",
            "passing": result.wasSuccessful(),
            "testsRun": result.testsRun,
            "failures": len(result.failures) + len(result.errors),
            "records": TRACE,
        }
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if result.wasSuccessful() else 1
    finally:
        unittest.TestCase.run = original_run
        uuid.uuid4 = original_uuid4


if __name__ == "__main__":
    raise SystemExit(main())
