<#
One daily session of the held-out v2 LLM-on run on the pre-registered 300-note sample
(docs/adr/0006-robustness-harness.md, "Held-out v2: frozen result and the 300-note LLM sample").

    powershell -ExecutionPolicy Bypass -File scripts\heldout_v2_llm_sample.ps1

The run must use the FROZEN pipeline (fingerprint e0ec5f8033264848), while main moves on. So it runs from a
separate git worktree:
  - on first use, the worktree is created next to this repository (..\HealthCare-heldout-v2-frozen) at the
    commit that added data/eval/heldout_v2_llm_sample.json (no pipeline file differs from the frozen code);
  - its data\build is a junction to this repository's data\build (terminology stores, the LLM response
    cache, the checkpoints; all git-ignored), so finished notes and cached calls are shared;
  - GROQ_API_KEY is read from this repository's .env and passed to the process environment only (never
    printed, never written to the worktree);
  - robustness_run.py refuses to run if the worktree's fingerprint is not the frozen one (strict checkpoint).
Then it writes the interim report for the finished sample notes (or the final report when all 300 are done).

Exit code: 0 all 300 done; 3 the free-tier budget stopped today's session (normal: run again tomorrow);
anything else is an error to look at. Output is appended to data\build\heldout_v2_llm_sample.log.
#>
param([string]$Worktree = "")

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $Worktree) { $Worktree = Join-Path (Split-Path $Repo -Parent) "HealthCare-heldout-v2-frozen" }
$Python = Join-Path $Repo ".venv\Scripts\python.exe"
$Log = Join-Path $Repo "data\build\heldout_v2_llm_sample.log"
$Sample = "data/eval/heldout_v2_llm_sample.json"

if (-not (Test-Path $Worktree)) {
    $commit = (git -C $Repo log --diff-filter=A --format=%H -- $Sample | Select-Object -Last 1)
    if (-not $commit) { throw "no commit adds $Sample" }
    git -C $Repo worktree add --detach $Worktree $commit
    if ($LASTEXITCODE -ne 0) { throw "git worktree add failed" }
}
$Build = Join-Path $Worktree "data\build"
if (-not (Test-Path $Build)) {
    New-Item -ItemType Junction -Path $Build -Target (Join-Path $Repo "data\build") | Out-Null
}

$line = Get-Content (Join-Path $Repo ".env") | Where-Object { $_ -match '^\s*GROQ_API_KEY\s*=' } | Select-Object -First 1
if (-not $line) { throw "GROQ_API_KEY not found in $Repo\.env" }
$env:GROQ_API_KEY = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")

$env:PYTHONUTF8 = "1"
# cmd does the redirection: PowerShell 5.1 would turn Python's stderr lines into errors and write UTF-16.
$common = "`"$Python`" -u scripts\robustness_run.py --profile heldout_v2 --n 1500 --llm --sample $Sample"
Push-Location $Worktree
try {
    Add-Content -Path $Log -Encoding Ascii -Value "==== $(Get-Date -Format o) session start ($Worktree)"
    cmd /c "$common --resume >> `"$Log`" 2>&1"
    $code = $LASTEXITCODE
    if ($code -eq 2 -or $code -eq 3) {
        cmd /c "$common --partial-report >> `"$Log`" 2>&1"
    }
    Add-Content -Path $Log -Encoding Ascii -Value "==== $(Get-Date -Format o) session end, exit $code"
} finally {
    Pop-Location
    Remove-Item Env:GROQ_API_KEY -ErrorAction SilentlyContinue
}
Write-Output "exit $code (0 = all 300 done; 3 = budget stopped today's session); log: $Log"
exit $code
