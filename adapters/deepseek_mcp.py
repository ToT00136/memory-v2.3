"""Fixed deepseek entry; authorization, persistence and replies share one engine."""
from adapters.model_memory_mcp import ModelMemoryMCP, main as run


class DeepSeekMemoryMCP(ModelMemoryMCP):
    def __init__(self, data_dir, resource_dir=None):
        super().__init__(data_dir, resource_dir, client_id="deepseek")


def main():
    run(client_id="deepseek")


if __name__ == "__main__":
    main()
