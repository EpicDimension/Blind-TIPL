<# Standalone census: no GMP, SQLite, or evaluator build dependency.
   Windows: .\census_l0_build.ps1
   POSIX:   c++ -std=c++17 -O2 census_l0.cpp -o build/census_l0
#>
[CmdletBinding()]
param(
    [ValidateSet('cl', 'clang')][string]$Compiler = 'cl',
    [string]$VcVars
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$buildDir = Join-Path $PSScriptRoot 'build'
if (!(Test-Path -LiteralPath $buildDir)) {
    New-Item -ItemType Directory -Path $buildDir | Out-Null
}
$buildItem = Get-Item -LiteralPath $buildDir
if (!$buildItem.PSIsContainer -or ($buildItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'build must be a normal directory inside the repository.'
}
if (!$VcVars) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path -LiteralPath $vswhere -PathType Leaf) {
        $vsDir = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if ($LASTEXITCODE -eq 0 -and $vsDir) {
            $VcVars = Join-Path $vsDir 'VC\Auxiliary\Build\vcvars64.bat'
        }
    }
}
if (!$VcVars -or !(Test-Path -LiteralPath $VcVars -PathType Leaf)) {
    throw 'Visual Studio C tools missing; pass -VcVars with vcvars64.bat.'
}
$VcVars = (Resolve-Path -LiteralPath $VcVars).Path
if ($VcVars -match '[%"\r\n]') { throw 'Unsupported character in the vcvars64.bat path.' }
$setupEnvironment = Get-NativeBuildEnvironment -VcVars $VcVars
$savedEnvironment = @{}
try {
    foreach ($name in $setupEnvironment.Keys) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $setupEnvironment[$name], 'Process')
    }
    $compilerExe = if ($Compiler -eq 'clang') {
        Join-Path $env:VCINSTALLDIR 'Tools\Llvm\x64\bin\clang-cl.exe'
    } else {
        Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\cl.exe'
    }
    $source = Resolve-NativeSourcePath $PSScriptRoot 'census_l0.cpp'
    $includeArgs = Get-NativeIncludeArgs $PSScriptRoot
    & $compilerExe /nologo /std:c++17 /EHsc /O2 /W4 @includeArgs $source "/Fo$(Join-Path $buildDir 'census_l0.obj')" "/Fe$(Join-Path $buildDir 'census_l0.exe')"
    if ($LASTEXITCODE -ne 0) { throw 'Census compilation failed.' }
} finally {
    foreach ($key in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnvironment[$key], 'Process')
    }
}
