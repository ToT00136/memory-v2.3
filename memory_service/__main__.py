"""python -m memory_service --config ./memory.json [--data-dir ./state]."""
import argparse
import os
from pathlib import Path
from http.server import ThreadingHTTPServer
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication, Handler


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description='Standalone Memory Core HTTP service')
    parser.add_argument('--config', required=True)
    parser.add_argument('--data-dir', default=os.environ.get('MEMORY_DATA_DIR', './state/memory'))
    parser.add_argument('--resource-dir', default=os.environ.get('MEMORY_RESOURCE_DIR', '.'))
    parser.add_argument('--port', type=int, default=5032)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    config = Path(args.config).resolve()
    app = MemoryApplication(config.parent, state_dir=args.data_dir,
                            configuration=RegisteredConfiguration(config_file=config),
                            resource_dir=args.resource_dir)
    try:
        with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
            server.app = app
            server.daemon_threads = True
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        app.close()


if __name__ == '__main__':
    main()
