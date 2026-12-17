"""Visualization-local entry; reuse the project's one memory service."""
import runpy
import sys
from pathlib import Path

project = Path(__file__).resolve().parents[2]
entry = project / 'scripts' / 'Open-MemoryGraph.py'
sys.argv[0] = str(entry)
runpy.run_path(str(entry), run_name='__main__')
