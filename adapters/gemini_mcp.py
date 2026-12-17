"""Fixed gemini entry; authorization, persistence and replies share one engine."""
from adapters.model_memory_mcp import ModelMemoryMCP, main as run


class GeminiMemoryMCP(ModelMemoryMCP):
    def __init__(self, data_dir, resource_dir=None):
        super().__init__(data_dir, resource_dir, client_id="gemini")


def main():
    run(client_id="gemini")


if __name__ == "__main__":
    main()
