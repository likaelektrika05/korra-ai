# ============================================================
# run_demo.ps1 - Project 16 Korra hazard detection and resolution, containerized demonstration.
# Lia Surguladze, COMPE 475 Fall 2026
#
# Run from the project folder (with .env beside docker-compose.yml):
#     powershell -ExecutionPolicy Bypass -File run_demo.ps1
# Output is shown on screen AND saved to evidence\NN_*.log
# ============================================================

param([int]$From = 0)   # e.g. -From 3 re-runs sections 03..09 only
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
    $line = "PS> korra-pipe " + ($Rest -join " ")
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

Section "01_contracts.log" "S1: CONTRACTS (interstage records now carry path_epoch; HazardEvent schema)"
K export-schemas --out contracts/pipeline

Section "02_structural.log" "S2: STRUCTURAL HAZARDS (detect before access, stall oldest-first, schedule around, timeout)"
K hazards --only "H01,H02,H03,H04,H05" --repeat 1 --verbose

Section "03_data.log" "S2: DATA HAZARDS (scoreboard, stall, forwarding, producer failure / timeout)"
K hazards --only "H06,H07,H08,H09,H10" --repeat 1 --verbose

Section "04_control.log" "S3: CONTROL HAZARDS (unresolved route, retry, amend -> flush + reroute, cancel, stale guard)"
K hazards --only "H11,H12,H13,H14,H15,H16,H17,H18,H19,H20,H21" --repeat 1 --verbose
Say "-> live: amend a request while its database item holds student_db (full trace)"
K ask --role instructor --name "Prof Nunez" --amend "Who is enrolled in CS101?" --at "granted:Q-ASK/S4/w0:student_db" --hold "Who is enrolled in COMPE475?"
Say "-> live: cancel a request while its item runs"
K ask --role instructor --name "Prof Nunez" --cancel-at "granted:Q-ASK/S4/w0:student_db" --hold "Who is enrolled in COMPE475?"

Section "05_hazard_matrix.log" "S4: INTEGRATED HAZARD MATRIX (22 scenarios x 3 runs; writes evidence\hazard_report.md)"
K hazards --repeat 3

Section "06_hazard_eval.log" "S4: COST OF HAZARD MANAGEMENT (stalls, retries, flushes, throughput; evidence\hazard_eval.md)"
K hazard-eval --repeat 3

Section "07_regression.log" "S4: PROJECT 15 STILL WORKS (coordination 10 rules, 51-case matrix, Project 14, C tool, Project 12)"
K coordination
K validate
Run "docker compose run --rm -T -e ROUTING_LOG=/app/evidence/p14_regression/routing_log.jsonl korra mp validate --cases tests/multipath_cases.json --out evidence/p14_regression"
Run "docker compose run --rm -T --entrypoint python korra tools/file_stats_tool.py tools/test.txt"
K legacy check-secrets --paths evidence

Section "08_database_down.log" "S4: REAL FAILURE (database stopped): controlled error, no hazard left unresolved"
Run "docker compose stop db"
Run "docker compose run --rm -T --no-deps korra ask --role instructor --name 'Prof Nunez' 'Who is enrolled in COMPE475?'"
Run "docker compose up -d --wait db"

Section "09_routing_log.log" "EVERY REQUEST RECORDED (evidence\routing_log.jsonl: path epoch + hazards, no secrets)"
Run "Get-Content evidence\routing_log.jsonl -Tail 6"
Run "(Get-Content evidence\routing_log.jsonl).Count"
Say "The image's environment holds no key or password:"
Run "docker image inspect korra16-pipeline --format '{{json .Config.Env}}'"

Write-Host ""
Write-Host "Demo complete. Logs are in $PSScriptRoot\evidence, diagrams in $PSScriptRoot\diagrams\p16" -ForegroundColor Cyan
