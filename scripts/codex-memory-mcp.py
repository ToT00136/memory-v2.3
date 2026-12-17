"""Standalone Codex stdio MCP entry point."""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.codex_mcp import main
if __name__ == "__main__":
    main()
