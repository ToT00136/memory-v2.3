param([switch]$Performance)
$ErrorActionPreference='Stop'
$base=[IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
. (Join-Path $PSScriptRoot 'AssetPaths.ps1')
$python = Get-MemoryPython (Split-Path -Parent $PSScriptRoot)
# MEMROY path bootstrap: repo root for embeddable + -m imports
$env:PYTHONPATH = $base
$node=(Get-Command node -ErrorAction Stop).Source
$logs=Join-Path $base 'tests\output\unit'
New-Item -ItemType Directory -Path $logs -Force|Out-Null

$testTemp=Join-Path $base 'runtime\test-temp'
New-Item -ItemType Directory -Path $testTemp -Force|Out-Null
$previousTemp=$env:TEMP;$previousTmp=$env:TMP
$env:TEMP=$testTemp;$env:TMP=$testTemp
try {
foreach($test in @('test_emotion_memory.py','test_emotion_recall.py','test_wormhole_recall.py','test_affective_api.py','test_write_journal.py','test_memory_semantics.py','test_memory_context_api.py','test_memory_correction.py','test_memory_store.py','test_memory_api.py','test_memory_embedding.py','test_memory_maintenance.py','test_memory_reranker.py','test_v2_pipeline.py','test_memory_v4_store.py','test_memory_v4_planner.py','test_memory_v4_api.py','test_memory_v4_pipeline.py','test_memory_v4_end_to_end.py')){
    & $python (Join-Path $base ('tests\'+$test)) -v 2>&1|Tee-Object -FilePath (Join-Path $logs ($test+'.log'))
    if($LASTEXITCODE -ne 0){throw ($test+' failed.')}
}
& $node --test (Join-Path $base 'tests\affect-state.test.mjs') (Join-Path $base 'tests\emotion-expression.test.mjs') (Join-Path $base 'tests\reply-grounding.test.mjs') (Join-Path $base 'tests\reply-review-stream.test.mjs') (Join-Path $base 'tests\memory-emotion-bridge.test.mjs') (Join-Path $base 'tests\answer-contract.test.mjs') (Join-Path $base 'tests\reply-intent.test.mjs') (Join-Path $base 'tests\dialogue-evaluation.test.mjs') (Join-Path $base 'tests\repair-lifecycle.test.mjs') (Join-Path $base 'tests\fact-slots.test.mjs') (Join-Path $base 'tests\conflict-arbitration.test.mjs') (Join-Path $base 'tests\working-memory.test.mjs') (Join-Path $base 'tests\memory-write-recovery.test.mjs') (Join-Path $base 'tests\event-dialogue.test.mjs') (Join-Path $base 'tests\memory-presentation.test.mjs') (Join-Path $base 'tests\memory-continuity.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\memory-extraction-contract.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\native-reply-envelope.test.mjs') (Join-Path $base 'tests\memory-grounding.test.mjs') (Join-Path $base 'tests\reply-envelope.test.mjs') (Join-Path $base 'tests\memory-v4-bridge-context.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\memory-v4-bridge-worker.test.mjs') (Join-Path $base 'tests\memory-v4-bridge.test.mjs') (Join-Path $base 'tests\memory-bridge.test.mjs') (Join-Path $base 'tests\integration.test.mjs') (Join-Path $base 'tests\native-integration.test.mjs') (Join-Path $base 'tests\conversation-director-acceptance.test.mjs') (Join-Path $base 'tests\conversation-style-v31.test.mjs') (Join-Path $base 'tests\native-director-wiring.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\conversation-director.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\memory-arbiter.test.mjs') (Join-Path $base 'platform\packages\dsh-social-bridge-plugin\tests\memory-bridge.test.mjs') 2>&1|Tee-Object -FilePath (Join-Path $logs 'node-tests.log')
if($LASTEXITCODE -ne 0){throw 'Node integration tests failed.'}
if($Performance){& $python (Join-Path $base 'tests\benchmark_memory.py');if($LASTEXITCODE -ne 0){throw 'Performance collection failed.'};& $python (Join-Path $base 'tests\benchmark_v2.py');if($LASTEXITCODE -ne 0){throw 'v2 HTTP performance collection failed.'}}
Write-Output 'All isolated tests passed. No live project service or WeChat was restarted.'

} finally {$env:TEMP=$previousTemp;$env:TMP=$previousTmp}
