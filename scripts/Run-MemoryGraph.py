"""Bootstrap the read-only viewer with the copy's isolated embedded Python."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.MemoryGraphService import main

if __name__ == '__main__':
    main()
