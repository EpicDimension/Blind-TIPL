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
  .\build.ps1 -TestSuite -Rebuild
  .\build.ps1 -TestSuite -Sanitize
  .\build.ps1 -D0 -SqliteProfile normal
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
    [switch]$Rebuild,
    [switch]$PassThru,
    [switch]$KeepLock,
    [string]$Include,
    [string]$Library,
    [string]$Runtime,
    [string]$VcVars,
    [ValidateSet('normal','corrected')][string]$SqliteProfile = 'corrected',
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
if ($Sanitize -and $PGO) {
    throw '-Sanitize and -PGO require separate builds.'
}
if ($Console) { $D0 = $true }
if ($BenchmarkPublic) {
    if ($Console -or $PGO) { throw '-BenchmarkPublic cannot be combined with -Console or -PGO.' }
    $D0 = $true
}
if ($D0 -and $ApiTest) { throw '-D0 or -Console cannot be combined with -ApiTest.' }
$externalSqlite = $SqliteInclude -or $SqliteLibrary -or $SqliteRuntime
$vendoredSqlite = $D0 -and !$NoSqlite -and !$externalSqlite -and $SqliteProfile -eq 'corrected'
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
$customOutput = $PSBoundParameters.ContainsKey('OutputName')
if (!$customOutput) {
    $OutputName = if ($Console) { 'console.exe' } elseif ($BenchmarkPublic) { 'benchmark-public.exe' }
                  elseif ($D0) { 'd0.exe' } elseif ($ApiTest) { 'test-api.exe' } else { 'pid.exe' }
    if ($PGO) { $OutputName = $OutputName.Replace('.exe', '-pgo.exe') }
}
$projectDir = $PSScriptRoot
$rootBuild = Get-NativeBuildDirectory -Root $projectDir

$explicitGmp = $Include -or $Library -or $Runtime
# Use stdin to avoid different native quoting in Windows PowerShell 5. Ask
# even with all three explicit paths so passing the same gmpy2 paths by hand
# keeps the normal location. Missing Python is fine when paths were supplied.
$gmpDiscovery = @'
import importlib.util,json,pathlib
s=importlib.util.find_spec("gmpy2")
p=pathlib.Path(s.origin).parent if s else None
print(json.dumps({"include":str(p),"library":str(p.parent/"gmpy2.libs"/"gmp.lib"),"runtime":str(p.parent/"gmpy2.libs"/"libgmp-10.dll")} if p else {}))
'@
$gmpPaths = $null
$locatedPython = Get-Command $Python -ErrorAction SilentlyContinue
if ($locatedPython) {
    $discovered = $gmpDiscovery | & $Python -B -
    if ($LASTEXITCODE -eq 0) { $gmpPaths = $discovered | ConvertFrom-Json }
}
if ((!$Include -or !$Library -or !$Runtime) -and !$gmpPaths.include) {
    throw 'GMP discovery failed; pass -Include, -Library and -Runtime.'
}
if (!$Include) { $Include = $gmpPaths.include }
if (!$Library) { $Library = $gmpPaths.library }
if (!$Runtime) { $Runtime = $gmpPaths.runtime }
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
if ($explicitGmp -and $gmpPaths.include -and ([IO.Path]::GetFullPath($gmpPaths.include) -ieq $Include) -and
    ([IO.Path]::GetFullPath($gmpPaths.library) -ieq $Library) -and
    ([IO.Path]::GetFullPath($gmpPaths.runtime) -ieq $Runtime)) { $explicitGmp = $false }
if ($externalSqlite -and (Split-Path -Leaf $Runtime) -eq (Split-Path -Leaf $SqliteRuntime)) {
    throw 'GMP and SQLite runtimes must use different file names.'
}
if ($vendoredSqlite -and (Split-Path -Leaf $Runtime) -eq 'sqlite3.dll') {
    throw 'GMP and SQLite runtimes must use different file names.'
}

# Separate publish directories for incompatible DLLs, including variants whose
# libraries have the same embedded DLL name. The ordinary profile keeps build/.
$hashes = @{}
$libraryTags = @()
if ($explicitGmp) {
    $key = Get-NativeBuildFingerprint @($Include,$Library,$Runtime)
    $libraryTags += 'gmp-' + $key.Substring(0,12)
}
if ($externalSqlite) {
    $key = Get-NativeBuildFingerprint @($SqliteInclude,$SqliteLibrary,$SqliteRuntime)
    $libraryTags += 'sqlite-' + $key.Substring(0,12)
} elseif ($D0 -and !$NoSqlite -and !$vendoredSqlite) {
    $libraryTags += 'sqlite-normal'
}
$buildDir = Get-NativeBuildDirectory -Root $projectDir -Compiler $Compiler -Sanitize:$Sanitize `
    -NoSqlite:$NoSqlite -OptimizeSize:$OptimizeSize -LibrariesTag ($libraryTags -join '-')
if ($customOutput -and !$NoSqlite) {
    $expected = switch ($OutputName) {
        'pid.exe' { !$D0 -and !$ApiTest }
        'test-api.exe' { $ApiTest }
        'test_api.exe' { $ApiTest }
        'd0.exe' { $D0 -and !$Console -and !$BenchmarkPublic -and !$PGO }
        'console.exe' { $Console -and !$PGO }
        default { $true }
    }
    if (!$expected) { throw "Output $OutputName is reserved for its standard target." }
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
$buildLock = $null
$staging = $null
$succeeded = $false
$retainLock = $false
try {
    foreach ($name in $setupEnvironment.Keys) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $setupEnvironment[$name], 'Process')
    }
    # Vcvars can replace INCLUDE. Listing the actual search roots also detects
    # a newly introduced higher-priority header that no old report could list.
    $codeppDir = Join-Path $projectDir 'Codepp'
    if ([IO.Directory]::Exists($codeppDir)) {
        $codeppTestingDir = Join-Path $codeppDir 'Testing'
    } else {
        $codeppDir = $projectDir
        $codeppTestingDir = $projectDir
    }
    $localIncludeArgs = Get-NativeIncludeArgs $projectDir
    $includeRoots = @($codeppDir, $codeppTestingDir, $Include, $SqliteInclude) + @($env:INCLUDE -split ';')
    if ($Compiler -eq 'clang') {
        $compilerExe = Join-Path $env:VCINSTALLDIR 'Tools\Llvm\x64\bin\clang-cl.exe'
    } else {
        $compilerExe = Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\cl.exe'
    }
    if (!(Test-Path -LiteralPath $compilerExe -PathType Leaf)) {
        throw "Compiler missing: $compilerExe"
    }
    $sanitizerArgs = @()
    $sanitizerDriver = @()
    $sanitizerLink = @()
    $sanitizerRuntime = $null
    if ($Sanitize) {
        $runtimeDir = Split-Path -Parent $compilerExe
        if ($Compiler -eq 'clang') {
            $clangResources = & $compilerExe /clang:-print-resource-dir
            if ($LASTEXITCODE -ne 0) { throw 'Cannot locate the Clang AddressSanitizer runtime.' }
            $runtimeDir = Join-Path $clangResources 'lib\windows'
        }
        $sanitizerRuntime = Join-Path $runtimeDir 'clang_rt.asan_dynamic-x86_64.dll'
        if (!(Test-Path -LiteralPath $sanitizerRuntime -PathType Leaf)) {
            throw "AddressSanitizer runtime missing: $sanitizerRuntime"
        }
        $sanitizerDriver = @('/fsanitize=address')
        $sanitizerArgs = $sanitizerDriver + @('/Z7')
        $sanitizerLink = @('/DEBUG', '/INCREMENTAL:NO')
    }
    if ($KeepLock -and !$PassThru) { throw '-KeepLock requires -PassThru.' }
    New-NativeBuildDirectory $rootBuild
    New-NativeBuildDirectory $buildDir
    $buildLock = Enter-NativeBuildLock $buildDir
    $objectDir = Join-Path $buildDir '.native-objects'
    $prefix = if ($PGO) { 'pgo-' } else { 'staging-' }
    $staging = Join-Path $buildDir ($prefix + [Guid]::NewGuid().ToString('N').Substring(0,12))
    $null = New-Item -ItemType Directory -Path $staging
    if (!$PGO) { New-NativeBuildDirectory $objectDir }
    else { $objectDir = $staging }

    $compilerInputs = @($compilerExe, (Resolve-Path -LiteralPath $VcVars).Path, $PSCommandPath,
                        (Join-Path $projectDir 'build_tools.ps1'))
    $linkInputs = @((Join-Path (Split-Path -Parent $compilerExe) 'link.exe'))
    if ($Compiler -eq 'cl') {
        $compilerInputs += @('c1.dll', 'c1xx.dll', 'c2.dll' | ForEach-Object {
            Join-Path (Split-Path -Parent $compilerExe) $_
        })
    } else {
        $linkInputs += Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\link.exe'
        $linkInputs += Join-Path (Split-Path -Parent $compilerExe) 'lld-link.exe'
    }
    $baseKey = @($Compiler, $env:VCToolsVersion, $env:WindowsSDKVersion, $env:VSCMD_ARG_TGT_ARCH)
    $compileKey = Get-NativeBuildFingerprint @($baseKey, $compilerInputs,
        @($compilerInputs | ForEach-Object { Get-NativeBuildFileHash $_ $hashes }),
        $env:CL, $env:_CL_, $env:INCLUDE,
        (Get-NativeIncludeNames $projectDir $includeRoots))
    $linkKey = Get-NativeBuildFingerprint @($compileKey, $linkInputs,
        @($linkInputs | ForEach-Object { Get-NativeBuildFileHash $_ $hashes }),
        $env:LIB, $env:LINK, $env:_LINK_, $sanitizerLink, $sanitizerDriver,
        @('msvcrt.lib', 'vcruntime.lib', 'ucrt.lib', 'kernel32.lib', 'oldnames.lib' | ForEach-Object {
            $implicit = Get-NativeLibraryPath $_
            @($implicit, (Get-NativeBuildFileHash $implicit $hashes))
        }))
    # Options may refer to files invisible to compiler dependency reports
    # (for example a response file or a library injected by LINK).
    $hasExtraOptions = $env:CL -or $env:_CL_ -or $env:LINK -or $env:_LINK_
    $artifacts = @{
        Compiler = $Compiler; Executable = $compilerExe; Staging = $staging; Objects = $objectDir
        Directory = $buildDir; Hashes = $hashes; Rebuild = ($Rebuild -or $PGO -or $hasExtraOptions); Debug = $Sanitize
        CompileKey = $compileKey; LinkKey = $linkKey; LinkDriver = $sanitizerDriver; LinkArguments = $sanitizerLink
        Compiled = 0; Linked = 0
    }

    Push-Location -LiteralPath $staging
    try {
        $outputStem = [IO.Path]::GetFileNameWithoutExtension($OutputName)
        # Keep warnings strict for our sources; GMP is an external dependency.
        # strtok is ISO C, but MSVC labels it deprecated unless this is defined.
        $commonArgs = @('/nologo', '/W4', '/WX', '/MD',
            '/D_CRT_SECURE_NO_WARNINGS', "/external:I$Include", '/external:W0') + $sanitizerArgs
        $sqliteLibraries = @()
        $sqliteArgs = @()
        Write-Host "Compiler: $compilerExe"
        if ($D0 -and !$NoSqlite) {
            $sqliteArgs += '/DD0_SQLITE'
            if ($externalSqlite) {
                $sqliteArgs += @("/I$SqliteInclude", "/external:I$SqliteInclude")
                $sqliteLibraries = @($SqliteLibrary)
            } elseif ($vendoredSqlite) {
                # The same DLL is loaded by the native suite and the private Python
                # profile. Keep the DLL independent of native ASan and PGO.
                $sqliteArtifacts = $artifacts.Clone()
                $sqliteArtifacts.Debug = $false
                $sqliteArtifacts.LinkDriver = @()
                $sqliteArtifacts.LinkArguments = @()
                $sqliteOptions = @('/nologo', '/TC', '/O2', '/MD',
                    '/DSQLITE_API=__declspec(dllexport)', '/DSQLITE_THREADSAFE=1',
                    '/DSQLITE_DEFAULT_SYNCHRONOUS=2', '/DSQLITE_DEFAULT_WAL_SYNCHRONOUS=2',
                    '/DSQLITE_ENABLE_COLUMN_METADATA')
                $sqliteObject = Join-Path $objectDir 'sqlite3.obj'
                $sqliteSource = Resolve-NativeSourcePath $projectDir 'sqlite3.c'
                $generation = Invoke-NativeCompile $sqliteSource $sqliteObject $sqliteOptions $sqliteArtifacts
                Invoke-NativeLink sqlite3 @($sqliteObject) @($generation) @() $sqliteArtifacts -Dll
                $artifacts.Compiled = $sqliteArtifacts.Compiled
                $artifacts.Linked = $sqliteArtifacts.Linked
                $SqliteRuntime = Join-Path $buildDir 'sqlite3.dll'
                $sqliteArgs += "/external:I$codeppDir"
                $sqliteLibraries = @(Join-Path $objectDir 'sqlite3.lib')
            } else {
                $sqliteArgs += '/DD0_WINSQLITE'
                $sqliteLibraries = @('winsqlite3.lib')
            }
        }
        $engine = @('pid', 'd0', 'l0_control', 'l0_topology', 'l0_generic')
        if ($TestSuite) {
            # Build each common translation unit once. Drivers which include
            # l0_generic.cpp directly link only the control core.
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
                test_recovery_checkpoint    = @('test_recovery_checkpoint') + $engine
            }
        } else {
            $targets = [ordered]@{}
            $targets[$outputStem] = if ($D0) {
                $entry = if ($Console) { 'console_main' } elseif ($BenchmarkPublic) { 'benchmark_public' }
                         else { 'd0_main' }
                @($entry) + $engine
            } elseif ($ApiTest) { @('test_api','pid') } else { @('main','pid') }
        }
        $built = @{}
        foreach ($target in $targets.Keys) {
            foreach ($stem in $targets[$target]) {
                if ($built.ContainsKey($stem)) { continue }
                $c = $stem -in @('pid', 'main', 'test_api')
                $sourceName = if ($stem -eq 'console_main') { 'd0_main.cpp' } elseif ($c) { "$stem.c" }
                              else { "$stem.cpp" }
                $source = Resolve-NativeSourcePath $projectDir $sourceName
                $options = if ($c) { @('/std:c11', '/TC') } else { @('/std:c++17', '/EHsc', '/TP') }
                $options = @($options) + $commonArgs
                if ($stem -in @('d0','test_sqlite_profile')) { $options += $sqliteArgs }
                $options += $localIncludeArgs
                if ($stem -eq 'd0' -and $Compiler -eq 'cl') { $options += '/bigobj' }
                if ($stem -eq 'console_main') { $options += '/DD0_INTERACTIVE_DEFAULT' }
                $options += if ($OptimizeSize) { '/O1', '/Gy', '/Gw' } elseif ($c) { '/O1' } else { '/O2' }
                if ($PGO) { $options += '/GL' }
                $object = Join-Path $objectDir "$stem.obj"
                $generation = Invoke-NativeCompile $source $object $options $artifacts
                $built[$stem] = @{ Path = $object; Generation = $generation }
            }
            $objects = @($targets[$target] | ForEach-Object { $built[$_].Path })
            $generations = @($targets[$target] | ForEach-Object { $built[$_].Generation })
            $libraries = @(if ($targets[$target] -contains 'd0') { $sqliteLibraries }) + @($Library)
            if ($PGO) {
                Copy-Item -LiteralPath $Runtime -Destination $staging
                if ($SqliteRuntime) { Copy-Item -LiteralPath $SqliteRuntime -Destination $staging }
                $linkArgs = @('/nologo', '/MD') + $objects + $libraries
                $profileLink = @('/link', '/LTCG', '/OPT:REF', '/OPT:ICF')
                $diagnostics = & $compilerExe @linkArgs /Fe:profile.exe @profileLink '/GENPROFILE:COUNTER32,PGD=workload.pgd'
                $exitCode = $LASTEXITCODE
                $diagnostics | ForEach-Object { Write-Host $_ }
                if ($exitCode -ne 0) { throw 'PGO instrumented link failed.' }
                $trainingArgs = @()
                if ($Console) { $trainingArgs += '--console' }
                if (!$NoSqlite) { $trainingArgs += '--sqlite' }
                $diagnostics = & $Python -B (Join-Path $projectDir 'pgo_workload.py') `
                    (Join-Path $staging 'profile.exe') @trainingArgs
                $exitCode = $LASTEXITCODE
                $diagnostics | ForEach-Object { Write-Host $_ }
                if ($exitCode -ne 0) { throw 'PGO training failed.' }
                $diagnostics = & $compilerExe @linkArgs "/Fe:$OutputName" @profileLink '/USEPROFILE:PGD=workload.pgd'
                $exitCode = $LASTEXITCODE
                $diagnostics | ForEach-Object { Write-Host $_ }
                if ($exitCode -ne 0) { throw "Link failed for $target (exit $exitCode)." }
                ++$artifacts.Linked
            } else {
                Invoke-NativeLink $target $objects $generations $libraries $artifacts
            }
        }
        # Parallel test processes can hold the existing DLL open on Windows.
        # Identical runtime bytes already satisfy the build dependency.
        $runtimes = @($Runtime)
        if ($externalSqlite) { $runtimes += $SqliteRuntime }
        if ($sanitizerRuntime) { $runtimes += $sanitizerRuntime }
        foreach ($runtimeSource in $runtimes) {
            $runtimeTarget = Join-Path $buildDir (Split-Path -Leaf $runtimeSource)
            if ((Get-NativeBuildFileHash $runtimeSource $hashes) -cne (Get-NativeBuildFileHash $runtimeTarget $hashes)) {
                $temporary = Join-Path $staging 'runtime-copy.dll'
                [IO.File]::Copy($runtimeSource, $temporary)
                Publish-NativeBuildFile $temporary $runtimeTarget
            }
        }
        if ($PGO) {
            Publish-NativeBuildFile (Join-Path $staging $OutputName) (Join-Path $buildDir $OutputName)
        }
        Write-Host "Native build: $($artifacts.Compiled) compiled, $($artifacts.Linked) linked"
        if ($TestSuite) { Write-Host "Built test suite in $buildDir" }
        else { Write-Host "Built: $(Join-Path $buildDir $OutputName)" }
        $succeeded = $true
    } finally {
        Pop-Location
    }
} finally {
    try {
        if ($staging -and (!$PGO -or $succeeded)) { Remove-NativeBuildStaging $staging $buildDir $prefix }
        $retainLock = $KeepLock -and $succeeded
    } finally {
        if ($buildLock -and !$retainLock) { $buildLock.Dispose() }
        foreach ($name in $savedEnvironment.Keys) {
            [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
        }
    }
}
if ($PassThru) {
    if ($KeepLock) {
        [pscustomobject]@{ Directory = $buildDir; Lock = $buildLock; SqliteRuntime = $SqliteRuntime }
    }
    else { $buildDir }
}
