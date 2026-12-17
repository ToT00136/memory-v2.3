# MemoryService ownership (phase 1)

The supported write-service topology is one MemoryService process per state
directory on one machine. The default directory is `<root>/state/memory`;
`--state-dir` selects another directory. The service resolves the selected path
before acquiring ownership, so alternate path spellings do not authorize a
second owner. Different state directories can run independently, including
under the same service root.

## Acquisition and lifetime

`MemoryApplication` acquires an exclusive, nonblocking OS lock on
`<state-dir>/.memory-service.lock` before creating or reading the service token,
opening the database, starting maintenance, or binding the HTTP listener.
POSIX uses `fcntl.flock`; Windows uses `msvcrt.locking` on a byte in the lock
file. The descriptor stays open throughout the application's lifetime,
including store refreshes and background maintenance. Shutdown releases the
lock after maintenance has stopped and the store has closed. If maintenance is
still stopping, ownership remains held.

A competing startup exits with an explicit error that the state directory is
already in use. An unavailable lock backend, permission failure, unsupported
filesystem operation, or any other acquisition exception also refuses startup;
the service never falls back to unlocked operation or PID-file ownership.

The operating system releases ownership when the process dies, including
POSIX `SIGKILL`. A replacement service can then acquire the same lock and run
the existing recovery path. The lock file remains on disk after normal or
abnormal exit. Its existence or contents do not establish ownership, and no
stale PID-file cleanup is needed. Do not delete or replace the lock file while
a service may be running: another process could otherwise lock a different
file inode and bypass the original owner.

## Limits

This is not a guarantee for cross-machine shared/network directories or
multi-process concurrent writes. Use separate local state directories for
independent service instances. Direct `MemoryStore` users and other writers
must not concurrently modify a service-owned state directory; the service
lock is a cooperative ownership boundary, not enforcement against arbitrary
filesystem writers.

The separate short-lived schema initialization lock in `StoreFileLock` protects
initialization of a store and its journal. It does not expand the service
contract into general multi-process concurrent-write support. SQLite's own
locking also does not make the scheduler snapshot and other state files safe
for multiple service owners.

## Offline regressions

The focused tests use real subprocesses, temporary directories and synthetic
local configuration. They exercise simultaneous startup, recovery after
`SIGKILL`, independent state directories, and patched lock failures without
model or API calls. Run Python tests from `tests/`:

```sh
cd tests
python3 -m unittest test_service_ownership test_store_file_lock test_restart_recovery
python3 -m unittest discover -p "test_*.py"
```

The `SIGKILL` cases require POSIX. Windows schema-mutex status and cleanup paths
also have mock-only tests. Passing these on POSIX does not establish native
Windows runtime coverage.
