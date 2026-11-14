<#
Build on Windows with Visual Studio C tools and GMP.
The optional gmpy2 package is only used to locate GMP headers and libraries:
the resulting program needs the GMP DLL, not Python.

Examples:
  .\build.ps1
  .\build.ps1 -Compiler clang -OutputName pid-clang.exe
  .\build.ps1 -Compiler clang -Sanitize -OutputName pid-asan.exe
  .\build.ps1 -ApiTest -OutputName test-api.exe
  .\build.ps1 -Console
  .\build.ps1 -D0
  .\build.ps1 -D0 -NoSqlite
  .\build.ps1 -D0 -OptimizeSize -OutputName d0-small.exe
  .\build.ps1 -D0 -Compiler clang -Sanitize -OutputName d0-asan.exe
  .\build.ps1 -Include C:\gmp\include -Library C:\gmp\lib\gmp.lib `
      -Runtime C:\gmp\bin\libgmp-10.dll
#>
[CmdletBinding()]
param(
    [ValidateSet('cl', 'clang')][string]$Compiler = 'cl',
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*\.exe$')][string]$OutputName = 'pid.exe',
    [switch]$Sanitize,
    [switch]$ApiTest,
    [switch]$D0,
    [switch]$Console,
    [switch]$NoSqlite,
    [switch]$OptimizeSize,
    [string]$Include,
    [string]$Library,
    [string]$Runtime,
    [string]$VcVars
)

$ErrorActionPreference = 'Stop'
if ($Sanitize -and $Compiler -ne 'clang') {
    throw '-Sanitize requires -Compiler clang.'
}
if ($Console) { $D0 = $true }
if ($D0 -and $ApiTest) { throw '-D0 or -Console cannot be combined with -ApiTest.' }
if ($D0 -and !$PSBoundParameters.ContainsKey('OutputName')) {
    $OutputName = if ($Console) { 'console.exe' } else { 'd0.exe' }
}
$projectDir = $PSScriptRoot
$buildDir = Join-Path $projectDir 'build'
$entryPoint = if ($ApiTest) { 'test_api.c' } else { 'main.c' }
$sourceNames = if ($D0) { @('pid.c', 'd0.cpp', 'l0_control.cpp', 'l0_topology.cpp', 'l0_generic.cpp', 'd0_main.cpp') } else { @('pid.c', $entryPoint) }
$sources = @($sourceNames | ForEach-Object { Join-Path $projectDir $_ })
foreach ($source in $sources) {
    if (!(Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "Missing source: $source"
    }
}

if (!$Include -or !$Library -or !$Runtime) {
    # -B prevents Python bytecode writes; finding the package does not import it.
    # Passing the script on stdin also works with Windows PowerShell 5,
    # whose native argument quoting otherwise strips the Python quotes.
    $gmpDiscovery = @'
import importlib.util,json,pathlib
s=importlib.util.find_spec("gmpy2")
p=pathlib.Path(s.origin).parent if s else None
print(json.dumps({"include":str(p),"library":str(p.parent/"gmpy2.libs"/"gmp.lib"),"runtime":str(p.parent/"gmpy2.libs"/"libgmp-10.dll")} if p else {}))
'@
    $gmpPaths = $gmpDiscovery | & python -B -
    if ($LASTEXITCODE -ne 0) { throw 'GMP discovery failed; pass -Include, -Library and -Runtime.' }
    $gmpPaths = $gmpPaths | ConvertFrom-Json
    if (!$Include) { $Include = $gmpPaths.include }
    if (!$Library) { $Library = $gmpPaths.library }
    if (!$Runtime) { $Runtime = $gmpPaths.runtime }
}
if (!$Include -or !(Test-Path -LiteralPath (Join-Path $Include 'gmp.h') -PathType Leaf)) {
    throw 'GMP header missing; pass -Include with the directory containing gmp.h.'
}
foreach ($dependency in @($Library, $Runtime)) {
    if (!$dependency -or !(Test-Path -LiteralPath $dependency -PathType Leaf)) {
        throw 'GMP library/runtime missing; pass matching -Library (.lib) and -Runtime (.dll) files.'
    }
}
$Include = (Resolve-Path -LiteralPath $Include).Path
$Library = (Resolve-Path -LiteralPath $Library).Path
$Runtime = (Resolve-Path -LiteralPath $Runtime).Path

if (!$VcVars) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path -LiteralPath $vswhere -PathType Leaf) {
        $vsDir = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if ($LASTEXITCODE -eq 0 -and $vsDir) {
            $VcVars = Join-Path $vsDir 'VC\Auxiliary\Build\vcvars64.bat'
        }
    }
    if (!$VcVars) {
        $VcVars = Join-Path $env:ProgramFiles 'Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat'
    }
}
if (!(Test-Path -LiteralPath $VcVars -PathType Leaf)) {
    throw 'Visual Studio C tools missing; pass -VcVars with the path to vcvars64.bat.'
}
$VcVars = (Resolve-Path -LiteralPath $VcVars).Path
# Only this validated batch-file path passes through cmd; compiler arguments
# are passed as a PowerShell argument array, including paths containing spaces.
if ($VcVars -match '[%"\r\n]') { throw 'Unsupported character in the vcvars64.bat path.' }
$setupEnvironment = & $env:ComSpec /d /c "call `"$VcVars`" >nul && set"
if ($LASTEXITCODE -ne 0) { throw 'Visual Studio environment setup failed.' }

$savedEnvironment = @{}
try {
    foreach ($line in $setupEnvironment) {
        $pair = $line -split '=', 2
        if ($pair.Count -ne 2 -or !$pair[0]) { continue }
        $savedEnvironment[$pair[0]] = [Environment]::GetEnvironmentVariable($pair[0], 'Process')
        [Environment]::SetEnvironmentVariable($pair[0], $pair[1], 'Process')
    }
    if ($Compiler -eq 'clang') {
        $compilerExe = Join-Path $env:VCINSTALLDIR 'Tools\Llvm\x64\bin\clang-cl.exe'
    } else {
        $compilerExe = Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\cl.exe'
    }
    if (!(Test-Path -LiteralPath $compilerExe -PathType Leaf)) {
        throw "Compiler missing: $compilerExe"
    }
    $sanitizerArgs = @()
    $sanitizerRuntime = $null
    if ($Sanitize) {
        $clangResources = & $compilerExe /clang:-print-resource-dir
        if ($LASTEXITCODE -ne 0) { throw 'Cannot locate the Clang AddressSanitizer runtime.' }
        $sanitizerRuntime = Join-Path $clangResources 'lib\windows\clang_rt.asan_dynamic-x86_64.dll'
        if (!(Test-Path -LiteralPath $sanitizerRuntime -PathType Leaf)) {
            throw "AddressSanitizer runtime missing: $sanitizerRuntime"
        }
        $sanitizerArgs = @('/fsanitize=address')
    }
    if (Test-Path -LiteralPath $buildDir) {
        $buildItem = Get-Item -LiteralPath $buildDir
        if (!$buildItem.PSIsContainer -or ($buildItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'build must be a normal directory inside 0_PID_system.'
        }
    } else {
        New-Item -ItemType Directory -Path $buildDir | Out-Null
    }
    # All object, executable and PDB outputs use this local working directory.
    Push-Location -LiteralPath $buildDir
    try {
        $outputStem = [IO.Path]::GetFileNameWithoutExtension($OutputName)
        # Keep warnings strict for our sources; GMP is an external dependency.
        # strtok is ISO C, but MSVC labels it deprecated unless this is defined.
        $commonArgs = @('/nologo', '/W4', '/WX', '/MD',
            '/D_CRT_SECURE_NO_WARNINGS', "/external:I$Include", '/external:W0') + $sanitizerArgs
        $sqliteLibraries = @()
        if ($D0 -and !$NoSqlite) {
            # SQLite is supplied by Windows 10+ and the Windows SDK; no
            # downloaded amalgamation or Python runtime dependency is needed.
            $commonArgs += @('/DD0_SQLITE', '/DD0_WINSQLITE')
            $sqliteLibraries = @('winsqlite3.lib')
        }
        Write-Host "Compiler: $compilerExe"
        if ($D0) {
            # Compile the public decoder as C; only the numerical engine and
            # its CLI use C++. Unique object names keep compiler variants apart.
            $objects = @()
            foreach ($source in $sources) {
                $sourceStem = [IO.Path]::GetFileNameWithoutExtension($source)
                $object = "$outputStem-$sourceStem.obj"
                $languageArgs = if ([IO.Path]::GetExtension($source) -eq '.c') {
                    @('/std:c11', '/TC')
                } else { @('/std:c++17', '/EHsc', '/TP') }
                if ($Compiler -eq 'cl' -and $sourceStem -eq 'd0') { $languageArgs += '/bigobj' }
                if ($Console -and $sourceStem -eq 'd0_main') { $languageArgs += '/DD0_INTERACTIVE_DEFAULT' }
                $optimizationArgs = if ($OptimizeSize) { @('/O1', '/Gy', '/Gw') } else { @('/O2') }
                $compilerArgs = $commonArgs + $languageArgs + $optimizationArgs + @('/c', $source,
                    "/Fo:$object", "/Fd:$outputStem.pdb")
                & $compilerExe @compilerArgs
                if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $source (exit $LASTEXITCODE)." }
                $objects += $object
            }
            $linkArgs = @('/nologo', '/MD') + $sanitizerArgs + $objects + $sqliteLibraries +
                @("/Fe:$OutputName", $Library, '/link', "/PDB:$outputStem-link.pdb")
            & $compilerExe @linkArgs
            if ($LASTEXITCODE -ne 0) { throw "C++ linking failed (exit $LASTEXITCODE)." }
        } else {
            $compilerArgs = $commonArgs + @('/std:c11', '/O1') + $sources +
                @("/Fe:$OutputName", "/Fd:$outputStem.pdb", $Library, '/link', "/PDB:$outputStem-link.pdb")
            & $compilerExe @compilerArgs
            if ($LASTEXITCODE -ne 0) { throw "C compilation failed (exit $LASTEXITCODE)." }
        }
        $runtimeTarget = Join-Path $buildDir (Split-Path -Leaf $Runtime)
        # Parallel test processes can hold the existing DLL open on Windows.
        # Identical runtime bytes already satisfy the build dependency.
        if (!(Test-Path -LiteralPath $runtimeTarget -PathType Leaf) -or
                (Get-FileHash -LiteralPath $Runtime -Algorithm SHA256).Hash -ne
                (Get-FileHash -LiteralPath $runtimeTarget -Algorithm SHA256).Hash) {
            Copy-Item -LiteralPath $Runtime -Destination $runtimeTarget -Force
        }
        if ($sanitizerRuntime) {
            Copy-Item -LiteralPath $sanitizerRuntime -Destination (Join-Path $buildDir (Split-Path -Leaf $sanitizerRuntime)) -Force
        }
        Write-Host "Built: $(Join-Path $buildDir $OutputName)"
    } finally {
        Pop-Location
    }
} finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
}
