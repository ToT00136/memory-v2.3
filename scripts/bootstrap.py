"""Launch checkout modules with an external/isolated embeddable interpreter."""
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
MODULES = {'memory_service', 'services.model_router', 'scripts.relocate_assets', 'scripts.build_distribution', 'unittest'}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in MODULES:
        raise SystemExit('Select memory_service, services.model_router, scripts.relocate_assets or scripts.build_distribution')
    module = sys.argv[1]
    sys.path.insert(0, str(ROOT))
    sys.argv = sys.argv[1:]
    runpy.run_module(module, run_name='__main__', alter_sys=True)


if __name__ == '__main__':
    main()
