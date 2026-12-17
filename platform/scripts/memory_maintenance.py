"""Legacy host import adapter; implementation is core.memory.MemoryOrganization."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from core.memory import MemoryOrganization as _implementation
globals().update({k:v for k,v in vars(_implementation).items() if not k.startswith("__")})
