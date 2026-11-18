function Get-NativeBuildEnvironment {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$VcVars)

    if (!(Test-Path -LiteralPath $VcVars -PathType Leaf)) {
        throw "Visual Studio environment script missing: $VcVars"
    }
    $batch = (Resolve-Path -LiteralPath $VcVars).Path
    if ($batch -match '[%"\r\n]') { throw 'Unsupported character in the vcvars path.' }

    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $env:ComSpec
    $start.Arguments = '/d /v:off /s /c "call "' + $batch + '" >nul && "%ComSpec%" /d /u /v:off /c set"'
    $start.UseShellExecute = $false
    $start.WorkingDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath('.')
    $start.RedirectStandardOutput = $true
    $start.StandardOutputEncoding = [Text.Encoding]::Unicode
    # Keep stderr independent and decode it outside PowerShell's native pipeline.
    $start.RedirectStandardError = $true
    $start.StandardErrorEncoding = [Console]::OutputEncoding
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stderr = $process.StandardError.ReadToEndAsync()
        $output = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
        $diagnostic = $stderr.GetAwaiter().GetResult()
        if ($diagnostic) { [Console]::Error.Write($diagnostic) }
        if ($process.ExitCode -ne 0) {
            throw "Visual Studio environment setup failed (exit $($process.ExitCode))."
        }
    } finally {
        $process.Dispose()
    }

    $environment = @{}
    foreach ($line in ($output -split '\r?\n')) {
        $pair = $line -split '=', 2
        if ($pair.Count -eq 2 -and $pair[0]) { $environment[$pair[0]] = $pair[1] }
    }
    return $environment
}

function Enable-PrivatePythonSqlite {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$SqliteRuntime,
        [Parameter(Mandatory)][string]$Directory,
        [string]$Python = 'python'
    )

    if (!(Test-Path -LiteralPath $SqliteRuntime -PathType Leaf)) {
        throw "SQLite DLL missing: $SqliteRuntime"
    }
    $runtime = (Resolve-Path -LiteralPath $SqliteRuntime).Path
    if ((Split-Path -Leaf $runtime) -ine 'sqlite3.dll') {
        throw 'The Windows Python test profile requires a runtime named sqlite3.dll.'
    }
    $directoryPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Directory)
    if ($directoryPath.Contains([IO.Path]::PathSeparator.ToString())) {
        throw "Private Python path contains a path-list separator: $directoryPath"
    }
    [IO.Directory]::CreateDirectory($directoryPath) | Out-Null
    $bootstrap = @'
import ctypes
import os

_pid_private_sqlite = ctypes.WinDLL(os.environ["PID_PRIVATE_PYTHON_SQLITE"])
'@
    [IO.File]::WriteAllText((Join-Path $directoryPath 'sitecustomize.py'), $bootstrap)

    $oldPath = $env:PYTHONPATH
    $oldRuntime = $env:PID_PRIVATE_PYTHON_SQLITE
    try {
        $env:PYTHONPATH = if ($oldPath) { $directoryPath + [IO.Path]::PathSeparator + $oldPath } else { $directoryPath }
        $env:PID_PRIVATE_PYTHON_SQLITE = $runtime
        $probe = @'
import sqlite3
import sys

site = sys.modules.get("sitecustomize")
dll = getattr(site, "_pid_private_sqlite", None)
if dll is None:
    sys.exit("Python did not preload the specified SQLite DLL")
dll.sqlite3_sourceid.restype = site.ctypes.c_char_p
with sqlite3.connect(":memory:") as db:
    actual = db.execute("select sqlite_source_id()").fetchone()[0]
if actual != dll.sqlite3_sourceid().decode("ascii"):
    sys.exit("Python loaded a different SQLite DLL")
version = sqlite3.sqlite_version_info
if not (version >= (3, 51, 3) or (3, 50, 7) <= version < (3, 51, 0) or
        (3, 44, 6) <= version < (3, 45, 0)):
    sys.exit("Python SQLite lacks the WAL reset fix: " + sqlite3.sqlite_version)
print(sqlite3.sqlite_version)
'@
        $version = $probe | & $Python -B -
        if ($LASTEXITCODE -ne 0 -or !$version) { throw 'Cannot activate corrected SQLite for Python.' }
        return $version
    } catch {
        $env:PYTHONPATH = $oldPath
        $env:PID_PRIVATE_PYTHON_SQLITE = $oldRuntime
        throw
    }
}
