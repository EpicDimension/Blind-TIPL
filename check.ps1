<#
Build the native drivers and run full test discovery from this checkout.

  .\check.ps1
  .\check.ps1 -SqliteProfile corrected -SqliteInclude C:\sqlite\include `
      -SqliteLibrary C:\sqlite\lib\sqlite3.lib -SqliteRuntime C:\sqlite\bin\sqlite3.dll
#>
[CmdletBinding()]
param(
    [ValidateSet('normal','corrected')][string]$SqliteProfile = 'normal',
    [ValidateSet('cl','clang')][string]$Compiler = 'cl',
    [switch]$Sanitize,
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
$options = @{ Compiler = $Compiler; Python = $Python; Sanitize = $Sanitize }
foreach ($name in @('Include','Library','Runtime','VcVars','SqliteInclude','SqliteLibrary','SqliteRuntime')) {
    if ($value = Get-Variable -Name $name -ValueOnly) {
        $options[$name] = (Resolve-Path -LiteralPath $value).Path
    }
}
if ($SqliteProfile -eq 'corrected' -and (!$SqliteInclude -or !$SqliteLibrary -or !$SqliteRuntime)) {
    throw 'The corrected profile requires -SqliteInclude, -SqliteLibrary and -SqliteRuntime.'
}
$savedPythonPath = $env:PYTHONPATH
$savedSqliteRuntime = $env:PID_PRIVATE_PYTHON_SQLITE
try {
    & (Join-Path $PSScriptRoot 'build.ps1') -TestSuite @options
    if ($SqliteProfile -eq 'corrected') {
        $private = Join-Path $PSScriptRoot 'build/python-sqlite'
        $version = Enable-PrivatePythonSqlite -Python $Python -SqliteRuntime $options.SqliteRuntime -Directory $private
        Write-Host "Private Python SQLite $version"
    }
    & $Python -B (Join-Path $PSScriptRoot 'check_suite.py') --sqlite-profile $SqliteProfile
    if ($LASTEXITCODE -ne 0) { throw "Test suite failed (exit $LASTEXITCODE)." }
} finally {
    $env:PYTHONPATH = $savedPythonPath
    $env:PID_PRIVATE_PYTHON_SQLITE = $savedSqliteRuntime
}
