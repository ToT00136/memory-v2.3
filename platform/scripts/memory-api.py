"""Legacy host entrypoint for services.MemoryService."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from services.MemoryService import *
if __name__ == "__main__": main()
