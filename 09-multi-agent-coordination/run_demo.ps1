# ============================================================
# run_demo.ps1 - Project 17 Korra multi-agent coordination, containerized demonstration.
# Lia Surguladze, COMPE 475 Fall 2026
#
# Run from the project folder (with .env beside docker-compose.yml):
#     powershell -ExecutionPolicy Bypass -File run_demo.ps1
# Output is shown on screen AND saved to evidence\NN_*.log
# ============================================================

param([int]$From = 0)   # e.g. -From 3 re-runs sections 03..11 only
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path evidence | Out-Null
if ($From -eq 0) { Remove-Item evidence\routing_log.jsonl -ErrorAction SilentlyContinue }
$global:Log = $null
$global:Skip = $false

function Section($file, $title) {
    $global:Skip = ([int]$file.Substring(0, 2)) -lt $From
    if ($global:Skip) { return }
    $global:Log = "evidence\$file"
    $head = @("", ("=" * 78), "  $title", "  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  (Docker)", ("=" * 78))
    $head | Out-File -Encoding utf8 $global:Log
    $head | ForEach-Object { Write-Host $_ -ForegroundColor Cyan }
}
function Say($text) {
    if ($global:Skip) { return }
    "# $text" | Out-File -Encoding utf8 -Append $global:Log
    Write-Host "# $text" -ForegroundColor Yellow
}
function K {
    param([Parameter(ValueFromRemainingArguments = $true)] $Rest)
    if ($global:Skip) { return }
    $line = "PS> korra-coord " + ($Rest -join " ")
    $line | Out-File -Encoding utf8 -Append $global:Log
    Write-Host $line -ForegroundColor Green
    $out = & docker compose run --rm -T korra @Rest 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE
    $out | Out-File -Encoding utf8 -Append $global:Log
    $out | ForEach-Object { Write-Host $_ }
    "(exit $code)" | Out-File -Encoding utf8 -Append $global:Log
    Write-Host "(exit $code)" -ForegroundColor DarkGray
}
function Run($cmd) {
    if ($global:Skip) { return }
    "PS> $cmd" | Out-File -Encoding utf8 -Append $global:Log
    Write-Host "PS> $cmd" -ForegroundColor Green
    $out = Invoke-Expression "$cmd 2>&1" | ForEach-Object { "$_" }
    $out | Out-File -Encoding utf8 -Append $global:Log
    $out | ForEach-Object { Write-Host $_ }
}


Section "00_build.log" "BUILD (stage 1 compiles + tests the C tool) AND START THE DATABASE"
Run "docker compose --progress plain build korra"
Run "docker compose up -d --wait db"
Run "docker compose ps"

Section "01_contracts.log" "CONTRACTS: coordination messages and records (contracts\coord\*.schema.json)"
K export-schemas --out contracts/coord

Section "02_task_graph.log" "S1: TASK GRAPH AND CONCURRENCY DESIGN (decompose, dependencies, resources, critical path)"
K plan
K scenarios --only "M01,M02" --verbose

Section "03_parallel_run.log" "S2: PARALLEL SCHEDULING (4 agent workers: full coordination trace, task table, joined state)"
K run --workers 4 --gantt gantt_run_N4.png --json evidence/run_N4.json
Say "-> same job, one worker (sequential baseline)"
K run --workers 1 --no-trace
K scenarios --only "M03,M04,M05,M06" --verbose

Section "04_policies.log" "S2: FAILURE, RETRY, TIMEOUT AND CANCELLATION POLICIES"
Say "-> timeout: q02.s0's tool hangs 700 ms, task timeout 0.3 s (its dependent is skipped, the late result refused)"
K run --workers 3 --fault "q02.s0:hold_ms=700" --timeout 0.3 --job-id J-TIMEOUT
Say "-> cancellation: the job is cancelled when q04.s0 starts"
K run --workers 2 --cancel-at "started:q04.s0" --job-id J-CANCEL
K scenarios --only "M07,M08,M09,M10,M11" --verbose

Section "05_sync.log" "S3: SYNCHRONIZATION AND SHARED-STATE PROTECTION (races, duplicates, reducer, contention, deadlock)"
K scenarios --only "M12,M13,M14,M15,M16,M17,M18" --verbose
Say "-> the same job, 8 workers, counters updated WITHOUT the lock: the no_lost_update invariant catches the race"
K run --workers 8 --unsafe --sim-ms 0 --service-ms 0 --no-trace --job-id J-UNSAFE
Say "-> and WITH the lock (normal mode): nothing lost"
K run --workers 8 --sim-ms 0 --service-ms 0 --no-trace --job-id J-SAFE

Section "06_aggregate.log" "S4: DETERMINISTIC AGGREGATION (every N, backend and completion order gives one digest)"
K scenarios --only "M19,M20" --verbose
Say "-> the LangGraph backend (fan-out / fan-in StateGraph) on the same job"
K run --workers 4 --backend langgraph --no-trace --job-id J-STD --gantt gantt_run_langgraph.png

Section "07_matrix.log" "INTEGRATED SCENARIO MATRIX (20 scenarios x 3 runs; writes evidence\coord_report.md)"
K scenarios --repeat 3

Section "08_evaluate.log" "S4: SEQUENTIAL VS CONCURRENT (strong + weak scaling, overhead, contention; evidence\coord_eval.md)"
K evaluate --repeat 3

Section "09_regression.log" "PROJECT 16 HAZARD CONTROLS AND EARLIER PROJECTS STILL WORK"
K pipe hazards --repeat 1
K pipe coordination
K pipe validate
Run "docker compose run --rm -T -e ROUTING_LOG=/app/evidence/p16/p14_regression/routing_log.jsonl korra pipe mp validate --cases tests/multipath_cases.json --out evidence/p16/p14_regression"
Run "docker compose run --rm -T --entrypoint python korra tools/file_stats_tool.py tools/test.txt"
K pipe legacy check-secrets --paths evidence

Section "10_database_down.log" "REAL FAILURE (database stopped): database tasks fail after a retry, code tasks finish, partial result"
Run "docker compose stop db"
Run "docker compose run --rm -T --no-deps korra run --workers 4 --no-trace --job-id J-DBDOWN"
Run "docker compose up -d --wait db"

Section "11_routing_log.log" "EVERY JOB RECORDED BY THE JOIN (evidence\routing_log.jsonl: one line per job, no secrets)"
Run "Get-Content evidence\routing_log.jsonl -Tail 4"
Run "(Get-Content evidence\routing_log.jsonl).Count"
Say "The image's environment holds no key or password:"
Run "docker image inspect korra17-coord --format '{{json .Config.Env}}'"

Write-Host ""
Write-Host "Demo complete. Logs are in $PSScriptRoot\evidence, charts in $PSScriptRoot\diagrams\p17" -ForegroundColor Cyan
