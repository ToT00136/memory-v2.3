[CmdletBinding()]
param([switch]$NoBrowser, [int]$Port = 5033)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'AssetPaths.ps1')
$python = Get-MemoryPython (Split-Path -Parent $PSScriptRoot)
# MEMROY path bootstrap: repo root for embeddable + -m imports
$env:PYTHONPATH = (Split-Path -Parent $PSScriptRoot)
$arguments = @((Join-Path $PSScriptRoot 'Open-MemoryGraph.py'), '--port', [string]$Port)
if ($NoBrowser) { $arguments += '--no-browser' }
& $python @arguments
exit $LASTEXITCODE
