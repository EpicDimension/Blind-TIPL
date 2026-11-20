<#
Build the native drivers and run full test discovery from this checkout.

  .\check.ps1
  .\check.ps1 -Sanitize
  .\check.ps1 -SqliteProfile normal
  .\check.ps1 -SqliteProfile corrected -SqliteInclude C:\sqlite\include `
      -SqliteLibrary C:\sqlite\lib\sqlite3.lib -SqliteRuntime C:\sqlite\bin\sqlite3.dll
#>
[CmdletBinding()]
param(
    [ValidateSet('normal','corrected')][string]$SqliteProfile = 'corrected',
    [ValidateSet('cl','clang')][string]$Compiler = 'cl',
    [switch]$Sanitize,
    [switch]$Timings,
    [ValidateSet(1,2)][int]$NativeJobs = 1,
    [ValidateRange(1,4)][int]$Jobs = 1,
    [switch]$Rebuild,
    [string]$Python = 'python',
    [string]$Include,
    [string]$Library,
    [string]$Runtime,
    [string]$VcVars,
    [string]$SqliteInclude,
    [string]$SqliteLibrary,
    [string]$SqliteRuntime
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$options = @{ Compiler = $Compiler; Python = $Python; Sanitize = $Sanitize; Rebuild = $Rebuild
              SqliteProfile = $SqliteProfile }
foreach ($name in @('Include','Library','Runtime','VcVars','SqliteInclude','SqliteLibrary','SqliteRuntime')) {
    if ($value = Get-Variable -Name $name -ValueOnly) {
        $options[$name] = (Resolve-Path -LiteralPath $value).Path
    }
}
$savedPythonPath = $env:PYTHONPATH
$savedSqliteRuntime = $env:PID_PRIVATE_PYTHON_SQLITE
$savedAsanOptions = $env:ASAN_OPTIONS
$savedSanitized = $env:PID_TEST_SANITIZED
$sanitizerLogs = $null
$build = $null
try {
    $buildTime = [Diagnostics.Stopwatch]::StartNew()
    $build = & (Join-Path $PSScriptRoot 'build.ps1') -TestSuite -PassThru -KeepLock @options
    if ($Timings) {
        $elapsed = $buildTime.Elapsed.TotalSeconds.ToString('F3', [Globalization.CultureInfo]::InvariantCulture)
        Write-Host "Timing phase Native build ${elapsed}s"
        if ($env:GITHUB_STEP_SUMMARY) {
            Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Encoding utf8 -Value "Native build: **${elapsed} s**`n"
        }
    }
    $nativeDir = $build.Directory
    if ($SqliteProfile -eq 'corrected') {
        $private = Join-Path $nativeDir 'python-sqlite'
        $version = Enable-PrivatePythonSqlite -Python $Python -SqliteRuntime $build.SqliteRuntime -Directory $private
        Write-Host "Private Python SQLite $version"
    }
    if ($Sanitize) {
        $env:PID_TEST_SANITIZED = '1'
        $name = 'diagnostics-' + [Guid]::NewGuid().ToString('N')
        $sanitizerLogs = (New-Item -ItemType Directory -Path (Join-Path $nativeDir $name)).FullName
        $logPath = Join-Path $sanitizerLogs 'report'
        $env:ASAN_OPTIONS = "${savedAsanOptions}:halt_on_error=1:log_path=`"$logPath`"".TrimStart(':')
    } else {
        $env:PID_TEST_SANITIZED = $null
    }
    $suiteArgs = @('--sqlite-profile', $SqliteProfile, '--native-dir', $nativeDir,
                   '--native-jobs', $NativeJobs, '--jobs', $Jobs)
    if ($Timings) { $suiteArgs += '--timings' }
    & $Python -B (Join-Path $PSScriptRoot 'check_suite.py') @suiteArgs
    if ($LASTEXITCODE -ne 0) { throw "Test suite failed (exit $LASTEXITCODE)." }
} finally {
    $env:PYTHONPATH = $savedPythonPath
    $env:PID_PRIVATE_PYTHON_SQLITE = $savedSqliteRuntime
    $env:ASAN_OPTIONS = $savedAsanOptions
    $env:PID_TEST_SANITIZED = $savedSanitized
    if ($build) { $build.Lock.Dispose() }
    if ($sanitizerLogs) {
        $failed = $false
        foreach ($report in Get-ChildItem -LiteralPath $sanitizerLogs -Filter 'report.*' -File) {
            if (Select-String -LiteralPath $report.FullName -Quiet -Pattern 'ERROR: (AddressSanitizer|LeakSanitizer)|AddressSanitizer:DEADLYSIGNAL|SUMMARY: AddressSanitizer') {
                Get-Content -LiteralPath $report.FullName | Write-Host
                $failed = $true
            }
        }
        if ($failed) { throw "AddressSanitizer diagnostics in $sanitizerLogs" }
    }
}
