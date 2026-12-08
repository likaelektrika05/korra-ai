# ============================================================
# run_p18_demo.ps1 - Project 18 live demo: the four required workflows + one measurement.
# Lia Surguladze, COMPE 475 Fall 2026
#
# Run from the Project 17 folder (Docker Desktop running, .env beside docker-compose.yml):
#     powershell -ExecutionPolicy Bypass -File run_p18_demo.ps1
# Press Enter between steps so you can talk over each one while recording.
# Every step is shown on screen AND saved to evidence\p18\NN_*.log (Part 2 evidence).
# ============================================================
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path evidence\p18 | Out-Null

function Step($file, $title, [string[]]$cmdArgs) {
    $log = "evidence\p18\$file"
    $head = @("", ("=" * 78), "  $title", "  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  (Docker)", ("=" * 78))
    $head | Out-File -Encoding utf8 $log
    $head | ForEach-Object { Write-Host $_ -ForegroundColor Cyan }
    $line = "PS> korra-coord " + ($cmdArgs -join " ")
    $line | Out-File -Encoding utf8 -Append $log
    Write-Host $line -ForegroundColor Green
    $out = & docker compose run --rm -T korra @cmdArgs 2>&1 | ForEach-Object { "$_" }
    $out | Out-File -Encoding utf8 -Append $log
    $out | ForEach-Object { Write-Host $_ }
    Write-Host ""
    Read-Host "Press Enter for the next step"
}

docker compose up -d --wait db

Step "01_database_search.log" "WORKFLOW 1: DATABASE SEARCH (load-store path, rule D1)" `
    @("pipe", "ask", "--role", "instructor", "--name", "Prof", "Who is enrolled in COMPE475?")

Step "02_code_analysis.log" "WORKFLOW 2: CODE ANALYSIS (ALU path, rule K1, C tool)" `
    @("pipe", "ask", "--role", "instructor", "--name", "Prof", "Analyze samples/grade_calc.py")

Step "03_overlap_hazards.log" "WORKFLOW 3: OVERLAPPING REQUESTS + HAZARDS (H01 structural stall, H08 RAW forwarding)" `
    @("pipe", "hazards", "--only", "H01,H08", "--repeat", "1", "--verbose")

Step "04_multi_agent_N4.log" "WORKFLOW 4: CONCURRENT MULTI-AGENT JOB (13 tasks, 4 workers)" `
    @("run", "--workers", "4")

Step "05_measure_N1.log" "MEASUREMENT A: same job, 1 worker (sequential baseline)" `
    @("run", "--workers", "1", "--no-trace")

Step "06_measure_N4.log" "MEASUREMENT B: same job, 4 workers" `
    @("run", "--workers", "4", "--no-trace")

Write-Host "Makespan lines (N=1 first, then N=4):" -ForegroundColor Yellow
Select-String -Path evidence\p18\05_measure_N1.log, evidence\p18\06_measure_N4.log -Pattern "METRICS:" |
    ForEach-Object { $_.Line } | Tee-Object -FilePath evidence\p18\07_measurement_summary.txt
Write-Host ""
Write-Host "Done. Part 2 evidence is in $PSScriptRoot\evidence\p18" -ForegroundColor Cyan
