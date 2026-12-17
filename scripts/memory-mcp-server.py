#!/usr/bin/env python
"""Checkout compatibility entry for the authenticated v2 MCP bridge."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters.mcp import main

if __name__ == '__main__':
    main()
