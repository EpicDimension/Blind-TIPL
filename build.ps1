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
  .\build.ps1 -BenchmarkPublic
  .\build.ps1 -TestSuite
  .\build.ps1 -D0 -NoSqlite
  .\build.ps1 -D0 -OptimizeSize -OutputName d0-small.exe
  .\build.ps1 -D0 -PGO
  .\build.ps1 -Console -PGO
  .\build.ps1 -D0 -Compiler clang -Sanitize -OutputName d0-asan.exe
  .\build.ps1 -D0 -SqliteInclude C:\sqlite -SqliteLibrary C:\sqlite\sqlite3.lib `
      -SqliteRuntime C:\sqlite\sqlite3.dll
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
    [switch]$BenchmarkPublic,
    [switch]$TestSuite,
    [switch]$NoSqlite,
    [switch]$OptimizeSize,
    [switch]$PGO,
    [string]$Include,
    [string]$Library,
    [string]$Runtime,
    [string]$VcVars,
    [string]$SqliteInclude,
    [string]$SqliteLibrary,
    [string]$SqliteRuntime,
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
if ($TestSuite) {
    if ($ApiTest -or $Console -or $BenchmarkPublic -or $NoSqlite -or $PGO -or
        $PSBoundParameters.ContainsKey('OutputName')) {
        throw '-TestSuite builds fixed targets with SQLite and is incompatible with a custom output, PGO or a standalone target.'
    }
    $D0 = $true
}
if ($Sanitize -and $Compiler -ne 'clang') {
    throw '-Sanitize requires -Compiler clang.'
}
if ($Console) { $D0 = $true }
if ($BenchmarkPublic) {
    if ($Console -or $PGO) { throw '-BenchmarkPublic cannot be combined with -Console or -PGO.' }
    $D0 = $true
}
if ($D0 -and $ApiTest) { throw '-D0 or -Console cannot be combined with -ApiTest.' }
$externalSqlite = $SqliteInclude -or $SqliteLibrary -or $SqliteRuntime
if ($externalSqlite) {
    if (!$D0 -or $NoSqlite -or !$SqliteInclude -or !$SqliteLibrary -or !$SqliteRuntime) {
        throw 'External SQLite requires -D0 or -Console, plus -SqliteInclude, -SqliteLibrary and -SqliteRuntime.'
    }
    foreach ($dependency in @((Join-Path $SqliteInclude 'sqlite3.h'), $SqliteLibrary, $SqliteRuntime)) {
        if (!(Test-Path -LiteralPath $dependency -PathType Leaf)) {
            throw "SQLite header, import library or runtime missing: $dependency"
        }
    }
    $SqliteInclude = (Resolve-Path -LiteralPath $SqliteInclude).Path
    $SqliteLibrary = (Resolve-Path -LiteralPath $SqliteLibrary).Path
    $SqliteRuntime = (Resolve-Path -LiteralPath $SqliteRuntime).Path
}
if ($PGO -and (!$D0 -or $Compiler -ne 'cl' -or $OptimizeSize)) {
    throw '-PGO requires -D0 or -Console with MSVC and its default optimization level.'
}
if ($D0 -and !$PSBoundParameters.ContainsKey('OutputName')) {
    $OutputName = if ($Console) { 'console.exe' } elseif ($BenchmarkPublic) { 'benchmark-public.exe' } else { 'd0.exe' }
    if ($PGO) { $OutputName = $OutputName.Replace('.exe', '-pgo.exe') }
}
$projectDir = $PSScriptRoot
$buildDir = Join-Path $projectDir 'build'
$entryPoint = if ($ApiTest) { 'test_api.c' } else { 'main.c' }
$sourceNames = if ($D0) {
    $main = if ($BenchmarkPublic) { 'benchmark_public.cpp' } else { 'd0_main.cpp' }
    @('pid.c', 'd0.cpp', 'l0_control.cpp', 'l0_topology.cpp', 'l0_generic.cpp', $main)
} else { @('pid.c', $entryPoint) }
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
    $gmpPaths = $gmpDiscovery | & $Python -B -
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
if ($externalSqlite -and (Split-Path -Leaf $Runtime) -eq (Split-Path -Leaf $SqliteRuntime)) {
    throw 'GMP and SQLite runtimes must use different file names.'
}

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
$setupEnvironment = Get-NativeBuildEnvironment -VcVars $VcVars

$savedEnvironment = @{}
try {
    foreach ($name in $setupEnvironment.Keys) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $setupEnvironment[$name], 'Process')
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
            throw 'build must be a normal directory inside this checkout.'
        }
    } else {
        New-Item -ItemType Directory -Path $buildDir | Out-Null
    }
    $outputDir = $buildDir
    if ($PGO) {
        # Isolate profiles and instrumented executables from installed binaries.
        $outputDir = (New-Item -ItemType Directory -Path (Join-Path $buildDir ("pgo-" + [Guid]::NewGuid().ToString('N').Substring(0,12)))).FullName
        Copy-Item -LiteralPath $Runtime -Destination $outputDir
        if ($externalSqlite) { Copy-Item -LiteralPath $SqliteRuntime -Destination $outputDir }
    }
    Push-Location -LiteralPath $outputDir
    try {
        $outputStem = [IO.Path]::GetFileNameWithoutExtension($OutputName)
        # Keep warnings strict for our sources; GMP is an external dependency.
        # strtok is ISO C, but MSVC labels it deprecated unless this is defined.
        $commonArgs = @('/nologo', '/W4', '/WX', '/MD',
            '/D_CRT_SECURE_NO_WARNINGS', "/external:I$Include", '/external:W0') + $sanitizerArgs
        $sqliteLibraries = @()
        if ($D0 -and !$NoSqlite) {
            $commonArgs += '/DD0_SQLITE'
            if ($externalSqlite) {
                $commonArgs += "/external:I$SqliteInclude"
                $sqliteLibraries = @($SqliteLibrary)
            } else {
                $commonArgs += '/DD0_WINSQLITE'
                $sqliteLibraries = @('winsqlite3.lib')
            }
        }
        Write-Host "Compiler: $compilerExe"
        if ($TestSuite) {
            # Build each common translation unit once. Drivers which include
            # l0_generic.cpp directly link only the control core.
            $engine = @('pid', 'd0', 'l0_control', 'l0_topology', 'l0_generic')
            $targets = [ordered]@{
                pid                         = @('main','pid')
                test_api                    = @('test_api','pid')
                d0                          = @('d0_main') + $engine
                console                     = @('console_main') + $engine
                census_l0                   = @('census_l0')
                test_l0_generic             = @('test_l0_generic_native','l0_control','l0_generic')
                test_l0_control_native      = @('test_l0_control_native','l0_control')
                test_l0_topology_native     = @('test_l0_topology_native','l0_topology')
                benchmark_l0_clocks_native  = @('benchmark_l0_clocks_native','l0_control')
                test_small_power_native     = @('test_small_power_native')
                test_finite_returns_monomial = @('test_finite_returns_monomial')
                test_finite_returns_native  = @('test_finite_returns_native')
                test_finite_returns_sqlite  = @('test_finite_returns_sqlite')
                test_positive_fir_native    = @('test_positive_fir_native')
                test_plan_prefix_activity   = @('test_plan_prefix_activity')
                test_cubic_convolution_native = @('test_cubic_convolution_native')
                test_jordan3_native         = @('test_jordan3_native')
                test_l0_core_bound          = @('test_l0_core_bound')
                test_matrix_intern_native   = @('test_matrix_intern_native') + $engine
                test_l0_lower_reader        = @('test_l0_lower_reader','l0_control')
                test_l0_orbit_lifetimes     = @('test_l0_orbit_lifetimes','l0_control')
                test_l0_orbit_restore       = @('test_l0_orbit_restore','l0_control')
                test_sqlite_profile         = @('test_sqlite_profile') + $engine
            }
            $built = @{}
            foreach ($target in $targets.Keys) {
                foreach ($stem in $targets[$target]) {
                    if ($built.ContainsKey($stem)) { continue }
                    $c = $stem -in @('pid', 'main', 'test_api')
                    $source = if ($stem -eq 'console_main') { 'd0_main.cpp' } elseif ($c) { "$stem.c" } else { "$stem.cpp" }
                    $options = if ($c) { @('/std:c11', '/TC') } else { @('/std:c++17', '/EHsc', '/TP') }
                    if ($stem -eq 'd0' -and $Compiler -eq 'cl') { $options += '/bigobj' }
                    if ($stem -eq 'console_main') { $options += '/DD0_INTERACTIVE_DEFAULT' }
                    $optimize = if ($OptimizeSize) { '/O1' } else { '/O2' }
                    $object = "check-$stem.obj"
                    & $compilerExe @commonArgs @options $optimize /c (Join-Path $projectDir $source) "/Fo:$object"
                    if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $source (exit $LASTEXITCODE)." }
                    $built[$stem] = $object
                }
                $objects = @($targets[$target] | ForEach-Object { $built[$_] })
                $libraries = @(if ($targets[$target] -contains 'd0') { $sqliteLibraries })
                & $compilerExe /nologo /MD @sanitizerArgs @objects @libraries $Library "/Fe:$target.exe"
                if ($LASTEXITCODE -ne 0) { throw "Link failed for $target (exit $LASTEXITCODE)." }
            }
        } elseif ($D0) {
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
                $optimizationArgs = @(if ($OptimizeSize) { '/O1', '/Gy', '/Gw' } else { '/O2' })
                if ($PGO) { $optimizationArgs += '/GL' }
                $compilerArgs = $commonArgs + $languageArgs + $optimizationArgs + @('/c', $source,
                    "/Fo:$object", "/Fd:$outputStem.pdb")
                & $compilerExe @compilerArgs
                if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $source (exit $LASTEXITCODE)." }
                $objects += $object
            }
            $linkArgs = @('/nologo', '/MD') + $sanitizerArgs + $objects + $sqliteLibraries + @($Library)
            if ($PGO) {
                $profileLink = @('/link', '/LTCG', '/OPT:REF', '/OPT:ICF')
                & $compilerExe @linkArgs /Fe:profile.exe @profileLink '/GENPROFILE:COUNTER32,PGD=workload.pgd'
                if ($LASTEXITCODE -ne 0) { throw 'PGO instrumented link failed.' }
                $trainingArgs = @()
                if ($Console) { $trainingArgs += '--console' }
                if (!$NoSqlite) { $trainingArgs += '--sqlite' }
                & $Python -B (Join-Path $projectDir 'pgo_workload.py') (Join-Path $outputDir 'profile.exe') @trainingArgs
                if ($LASTEXITCODE -ne 0) { throw 'PGO training failed.' }
                & $compilerExe @linkArgs "/Fe:$OutputName" @profileLink '/USEPROFILE:PGD=workload.pgd'
            } else {
                & $compilerExe @linkArgs "/Fe:$OutputName" '/link' "/PDB:$outputStem-link.pdb"
            }
            if ($LASTEXITCODE -ne 0) { throw "C++ linking failed (exit $LASTEXITCODE)." }
        } else {
            $compilerArgs = $commonArgs + @('/std:c11', '/O1') + $sources +
                @("/Fe:$OutputName", "/Fd:$outputStem.pdb", $Library, '/link', "/PDB:$outputStem-link.pdb")
            & $compilerExe @compilerArgs
            if ($LASTEXITCODE -ne 0) { throw "C compilation failed (exit $LASTEXITCODE)." }
        }
        # Parallel test processes can hold the existing DLL open on Windows.
        # Identical runtime bytes already satisfy the build dependency.
        $runtimes = @($Runtime)
        if ($externalSqlite) { $runtimes += $SqliteRuntime }
        foreach ($runtimeSource in $runtimes) {
            $runtimeTarget = Join-Path $buildDir (Split-Path -Leaf $runtimeSource)
            if (!(Test-Path -LiteralPath $runtimeTarget -PathType Leaf) -or
                    (Get-FileHash -LiteralPath $runtimeSource -Algorithm SHA256).Hash -ne
                    (Get-FileHash -LiteralPath $runtimeTarget -Algorithm SHA256).Hash) {
                Copy-Item -LiteralPath $runtimeSource -Destination $runtimeTarget -Force
            }
        }
        if ($sanitizerRuntime) {
            Copy-Item -LiteralPath $sanitizerRuntime -Destination (Join-Path $buildDir (Split-Path -Leaf $sanitizerRuntime)) -Force
        }
        if ($PGO) {
            Copy-Item -LiteralPath $OutputName -Destination (Join-Path $buildDir $OutputName) -Force
        }
        if ($TestSuite) { Write-Host "Built test suite in $buildDir" }
        else { Write-Host "Built: $(Join-Path $buildDir $OutputName)" }
    } finally {
        Pop-Location
    }
} finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
}
