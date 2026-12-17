"""Fixed codex entry; authorization, persistence and replies share one engine."""
from adapters.model_memory_mcp import (
    ModelMemoryMCP, ToolResponseError, SCOPE, SUBJECT, LIMITS, CAPABILITIES, TOOLS,
    main as run,
)


class CodexMemoryMCP(ModelMemoryMCP):
    def __init__(self, data_dir, resource_dir=None):
        super().__init__(data_dir, resource_dir, client_id="codex")


def main():
    run(client_id="codex")


if __name__ == "__main__":
    main()
