"""Run a local write, recall, evidence lookup and source revocation on synthetic data."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
from threading import Thread

from core.utf8_io import configure_utf8_io
from memory_sdk import MemoryClient
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import Handler, MemoryApplication


def demonstrate(client: MemoryClient, scope: dict) -> None:
    subject = "project:demo"
    ref = {"subjectId": subject, "sourceId": "release-notes-01"}
    decision = "星河项目的发布窗口定在周五下午。"
    version = client.capabilities(scope)["memoryGeneration"]
    saved = client.remember({
        "scope": scope,
        "expectedGeneration": version,
        "idempotencyKey": "demo-write-01",
        "items": [{
            "subjectId": subject, "kind": "decision", "content": decision,
            "sourceRefs": [ref],
        }],
        "sourceRecords": [{
            **ref, "kind": "meeting_note", "content": decision,
            "observedAt": datetime.now(timezone.utc).isoformat(),
        }],
    })
    print("写入  " + decision)
    context = {"scope": scope, "subjectIds": [subject], "perspective": "self",
               "expectedGeneration": saved["memoryGeneration"]}
    query = "星河项目 发布窗口"
    hits = client.recall({**context, "query": query})["data"]["items"]
    if not hits or hits[0]["content"] != decision:
        raise RuntimeError("没有召回刚写入的决策")
    print(f"召回  {len(hits)} 条")
    evidence = client.evidence({
        **context, "memoryIds": saved["data"]["memoryIds"],
    })["data"]["items"]
    if not evidence or evidence[0]["sourceRef"]["sourceId"] != ref["sourceId"]:
        raise RuntimeError("决策的来源与写入时不一致")
    print("来源  " + evidence[0]["sourceRef"]["sourceId"])
    revoked = client.revoke({
        "scope": scope, "sourceRefs": [ref], "idempotencyKey": "demo-revoke-01",
        "expectedGeneration": saved["memoryGeneration"],
    })
    hits = client.recall({
        **context, "query": query, "expectedGeneration": revoked["memoryGeneration"],
    })["data"]["items"]
    if hits:
        raise RuntimeError("撤销唯一来源后仍然召回了这条决策")
    print("撤销来源后再次召回  0 条")


def main() -> None:
    configure_utf8_io()
    config = json.loads(Path(__file__).with_name("memory.example.json").read_text(encoding="utf-8"))
    scope = config["scopes"][0]["scope"]
    # Inject a one-use credential into this process only. Never use the host's store.
    token = secrets.token_urlsafe(32)
    principal = config["credentials"][0]
    principal.pop("tokenEnv")
    principal["token"] = token
    with tempfile.TemporaryDirectory(prefix="memory-v23-") as directory:
        app = MemoryApplication(directory, configuration=RegisteredConfiguration(config),
                                state_dir=Path(directory) / "state", resource_dir=directory)
        try:
            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                server.app = app
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
                thread.start()
                try:
                    client = MemoryClient(f"http://127.0.0.1:{server.server_port}", lambda: token)
                    demonstrate(client, scope)
                finally:
                    server.shutdown()
                    thread.join()
        finally:
            app.close()


if __name__ == "__main__":
    main()
