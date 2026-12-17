# Windows embeddable CPython (`runtime/python313`)

This tree often ships the **embeddable** distribution. Its `python*._pth` file
isolates `sys.path`: `python -m services.MemoryGraphService` then fails with
`No module named 'services'` unless the repo root is listed.

## Required `python313._pth` (or `python3xx._pth`)

Place next to `python.exe` inside `runtime/python313/`:

```
python313.zip
.
../..
import site
```

- `../..` is the repository root (two levels up from `runtime/python313`).
- `import site` enables `sitecustomize` / `.pth` processing if you add any.

If the file already exists, **append** the repo-root line and uncomment
`import site` rather than replacing vendor lines blindly.

## Launchers

Prefer the scripts under `scripts/` (`Run-MemoryGraph.py`, `Test-Memory.ps1`,
`run-tests.ps1`): they resolve the repo root from their own location and put it
on `PYTHONPATH` / `sys.path` even when `._pth` was left untouched.

## Verification

```
python -c "import sys; print(sys.path)"
python -m services.MemoryGraphService --help
```
