<#
Stage the Windows x64 runtime for the blind_tipl platform wheel.
Install the official gmpy2==2.3.1 wheel in the build Python first.
#>
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$VcVars
)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
. (Join-Path $project 'build_tools.ps1')

if (!$VcVars) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    $installation = & $vswhere -latest -products '*' `
        -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($LASTEXITCODE -ne 0 -or !$installation) { throw 'Visual Studio C++ x64 tools are required.' }
    $VcVars = Join-Path $installation 'VC\Auxiliary\Build\vcvars64.bat'
}
$visualStudio = Get-NativeBuildEnvironment -VcVars $VcVars
$dumpbin = Join-Path $visualStudio.VCToolsInstallDir 'bin\Hostx64\x64\dumpbin.exe'
$redist = Join-Path $visualStudio.VCToolsRedistDir 'x64\Microsoft.VC143.CRT'

$gmpCheck = @'
from importlib.metadata import distribution
import gmpy2

if distribution('gmpy2').version != '2.3.1' or gmpy2.mp_version() != 'GMP 6.3.0':
    raise SystemExit('Expected the Windows x64 gmpy2 2.3.1 wheel with GMP 6.3.0.')
'@
$gmpCheck | & $Python -B -
if ($LASTEXITCODE -ne 0) { throw 'Pinned GMP build dependency is unavailable.' }

$archive = Join-Path $project 'gmp-6.3.0.tar.xz'
$windows = Join-Path $project 'build\native-wheel\windows'
$runtime = Join-Path $windows 'runtime'
New-NativeBuildDirectory $windows
New-NativeBuildDirectory $runtime

function Get-WindowsImports([string]$Image) {
    $headers = & $dumpbin /nologo /headers $Image
    if ($LASTEXITCODE -ne 0 -or !($headers -match '^\s*8664 machine \(x64\)\s*$')) {
        throw "Expected a Windows x64 executable or DLL: $Image"
    }
    $listing = & $dumpbin /nologo /dependents $Image
    if ($LASTEXITCODE -ne 0) { throw "Cannot inspect the dependencies of $Image" }
    foreach ($line in $listing) {
        if ($line -match '^\s+([\w.-]+\.dll)\s*$') { $Matches[1].ToLowerInvariant() }
    }
}

$build = & (Join-Path $project 'build.ps1') -D0 -SqliteProfile corrected `
    -Python $Python -VcVars $VcVars -PassThru -KeepLock
try {
    $files = [ordered]@{
        'd0.exe' = Join-Path $build.Directory 'd0.exe'
        'libgmp-10.dll' = Join-Path $build.Directory 'libgmp-10.dll'
        'sqlite3.dll' = $build.SqliteRuntime
    }
    $crtNames = @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')
    $systemNames = @('kernel32.dll', 'ucrtbase.dll')
    $pending = [Collections.Generic.Queue[string]]::new()
    foreach ($name in $files.Keys) { $pending.Enqueue($name) }
    $imports = [ordered]@{}
    while ($pending.Count) {
        $name = $pending.Dequeue()
        $imports[$name] = @(Get-WindowsImports $files[$name])
        foreach ($dependency in $imports[$name]) {
            if ($files.Contains($dependency) -or $dependency -in $systemNames -or
                $dependency -match '^api-ms-win-(core|crt)-') { continue }
            if ($dependency -notin $crtNames) { throw "Unexpected Windows import in $name`: $dependency" }
            $files[$dependency] = Join-Path $redist $dependency
            $pending.Enqueue($dependency)
        }
    }
    if ('sqlite3.dll' -notin $imports['d0.exe'] -or 'libgmp-10.dll' -notin $imports['d0.exe']) {
        throw 'The staged engine must link against the bundled GMP and SQLite DLLs.'
    }

    $notices = @('THIRD-PARTY.txt', 'GMP-LGPL-3.0.txt', 'GMP-GPL-2.0.txt', 'GMP-GPL-3.0.txt')
    $allowedFiles = @($files.Keys) + $notices
    foreach ($existing in Get-ChildItem -LiteralPath $runtime -Force) {
        if ($existing.Name -notin $allowedFiles -or $existing.PSIsContainer -or
            ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected file in the staging directory: $($existing.FullName)"
        }
    }
    $hashes = [ordered]@{}
    foreach ($name in $files.Keys) {
        $file = Join-Path $runtime $name
        Copy-Item -LiteralPath $files[$name] -Destination $file -Force
        $hashes[$name] = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    }
} finally {
    $build.Lock.Dispose()
}

$writeGmpLicenses = @'
from pathlib import Path
import sys
import tarfile

source, target = map(Path, sys.argv[1:])
with tarfile.open(source, 'r:xz') as archive:
    for member, name in (
        ('COPYING.LESSERv3', 'GMP-LGPL-3.0.txt'),
        ('COPYINGv2', 'GMP-GPL-2.0.txt'),
        ('COPYINGv3', 'GMP-GPL-3.0.txt'),
    ):
        with archive.extractfile(f'gmp-6.3.0/{member}') as license_file:
            (target / name).write_bytes(license_file.read())
'@
$writeGmpLicenses | & $Python -B - $archive $runtime
if ($LASTEXITCODE -ne 0) { throw 'Cannot stage the GMP license texts.' }

@'
The libgmp-10.dll file comes from the Windows x64 gmpy2 2.3.1 wheel.
It is GMP 6.3.0, available under LGPL 3 or later, or GPL 2 or later.
Source archive: https://ftp.gnu.org/gnu/gmp/gmp-6.3.0.tar.xz
Upstream build instructions and patches: https://github.com/gmpy2/gmpy2/tree/v2.3.1/scripts
GMP terms: https://gmplib.org/manual/Copying

SQLite is built from the amalgamation in Codepp/. It is in the public domain.
The three MSVC runtime DLLs are from the Visual Studio x64 redistributable directory.
'@ | Set-Content -LiteralPath (Join-Path $runtime 'THIRD-PARTY.txt') -Encoding utf8

[ordered]@{
    gmp_wheel = 'gmpy2 2.3.1 (Windows x64)'
    gmp_source_sha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    vc_tools_version = $visualStudio.VCToolsVersion
    vc_redist = Split-Path -Leaf $visualStudio.VCToolsRedistDir.TrimEnd('\')
    sha256 = $hashes
    imports = $imports
} | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $windows 'dependencies.json') -Encoding utf8

Write-Output $runtime
