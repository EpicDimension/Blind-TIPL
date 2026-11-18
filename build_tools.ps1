function Get-NativeBuildDirectory {
    param([string]$Root, [string]$Compiler, [switch]$Sanitize,
          [switch]$NoSqlite, [switch]$OptimizeSize, [string]$LibrariesTag)

    $rootBuild = Join-Path $Root 'build'
    $profile = @()
    if ($Sanitize) {
        $profile += if ($Compiler -eq 'clang') { 'clang-asan' } else { 'msvc-asan' }
    } elseif ($Compiler -eq 'clang') { $profile += 'clang' }
    if ($NoSqlite) { $profile += 'nosqlite' }
    if ($OptimizeSize) { $profile += 'size' }
    if ($LibrariesTag) { $profile += $LibrariesTag }
    if (!$profile.Count) { return $rootBuild }
    return (Join-Path $rootBuild ($profile -join '-'))
}

function Get-NativeBuildFingerprint([object]$Data) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Data -Depth 10 -Compress))
        return [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
}

function New-NativeBuildDirectory([string]$Path) {
    [IO.Directory]::CreateDirectory($Path) | Out-Null
    $item = Get-Item -LiteralPath $Path -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Build output must be a normal directory inside this checkout: $Path"
    }
}

function Enter-NativeBuildLock([string]$Directory) {
    $path = Join-Path $Directory '.native-build.lock'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        if (Test-Path -LiteralPath $path) {
            $item = Get-Item -LiteralPath $path -Force
            if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Invalid build lock path: $path"
            }
        }
        try {
            return [IO.File]::Open($path, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite,
                                  [IO.FileShare]::None)
        } catch [IO.IOException] {
            # PowerShell can wrap the IOException raised by the static method.
            $errorCode = $_.Exception.GetBaseException().HResult -band 0xffff
            if ($errorCode -notin 32, 33) { throw }
            Start-Sleep -Milliseconds 150
        }
    } while ($timer.Elapsed.TotalMinutes -lt 5)
    throw "Native build output is locked by another build or check: $Directory"
}

function Publish-NativeBuildFile([string]$Source, [string]$Target) {
    for ($attempt = 0; ; ++$attempt) {
        try {
            if ([IO.File]::Exists($Target)) { [IO.File]::Replace($Source, $Target, [NullString]::Value) }
            else { [IO.File]::Move($Source, $Target) }
            return
        } catch [IO.IOException] {
            # Short antivirus scans and just-terminated Windows executables
            # can delay publication. A genuinely open executable stays intact.
            $errorCode = $_.Exception.GetBaseException().HResult -band 0xffff
            if ($attempt -eq 5 -or $errorCode -notin 5, 32, 33, 1175) { throw }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Remove-NativeBuildStaging([string]$Path, [string]$Parent, [string]$Prefix) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if (!$item) { return }
    if (!$item.PSIsContainer -or $item.Parent.FullName -ine [IO.Path]::GetFullPath($Parent) -or
        !$item.Name.StartsWith($Prefix, [StringComparison]::Ordinal) -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected native build staging directory: $Path"
    }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

function Get-NativeBuildFileHash([string]$Path, [hashtable]$Hashes) {
    if (!$Hashes.ContainsKey($Path)) {
        $Hashes[$Path] = if ([IO.File]::Exists($Path)) {
            (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
        } else { '' }
    }
    return $Hashes[$Path]
}

function Get-NativeBuildStamp([string]$Path) {
    if (![IO.File]::Exists($Path)) { return $null }
    $text = [IO.File]::ReadAllText($Path)
    try { return (ConvertFrom-Json -InputObject $text -ErrorAction Stop) }
    catch { return $null }
}

function Write-NativeBuildStamp([string]$Staging, [string]$Path, [object]$Stamp) {
    $temporary = Join-Path $Staging 'stamp.json'
    [IO.File]::WriteAllText($temporary, (ConvertTo-Json -InputObject $Stamp -Depth 8 -Compress))
    Publish-NativeBuildFile $temporary $Path
}

function Get-NativeBuildDependencies([string]$Path, [string]$Compiler) {
    $text = Get-Content -LiteralPath $Path -Raw -Encoding UTF8
    if ($Compiler -eq 'cl') {
        $record = ConvertFrom-Json -InputObject $text
        if (!$record.Data.Source -or $null -eq $record.Data.Includes) { throw "Invalid MSVC dependencies: $Path" }
        return @($record.Data.Source) + @($record.Data.Includes)
    }

    # The clang-cl target is fixed, so a Windows drive colon cannot split the rule.
    $text = $text -replace '\\\r?\n', ''
    if (!$text.StartsWith('pid_target:')) { throw "Invalid clang-cl dependencies: $Path" }
    foreach ($match in [regex]::Matches($text.Substring(11), '(?:\\[ \t#:\\]|[^ \t\r\n])+')) {
        [regex]::Replace($match.Value, '\\([ \t#:\\])', '${1}').Replace('$$', '$')
    }
}

function Resolve-NativeSourcePath([string]$Root, [string]$FileName) {
    foreach ($dir in @((Join-Path $Root 'Codepp'), (Join-Path $Root 'Codepp\Testing'), $Root)) {
        $candidate = Join-Path $dir $FileName
        if ([IO.File]::Exists($candidate)) { return $candidate }
    }
    throw "Missing source: $(Join-Path $Root $FileName)"
}

function Get-NativeIncludeArgs([string]$Root) {
    $includeArgs = @()
    $codepp = Join-Path $Root 'Codepp'
    $testing = Join-Path $codepp 'Testing'
    if ([IO.Directory]::Exists($codepp)) { $includeArgs += "/I$codepp" }
    if ([IO.Directory]::Exists($testing)) { $includeArgs += "/I$testing" }
    if (!$includeArgs.Count) { $includeArgs += "/I$Root" }
    return $includeArgs
}

function Get-NativeIncludeNames([string]$Project, [string[]]$Directories) {
    $extensions = @('.h', '.hh', '.hpp', '.hxx', '.inc', '.inl', '.c', '.cc', '.cpp', '.cxx')
    $projectFull = [IO.Path]::GetFullPath($Project).TrimEnd('\', '/')
    $projectPrefix = $projectFull + [IO.Path]::DirectorySeparatorChar
    $listing = foreach ($directory in $Directories | Select-Object -Unique) {
        if (![IO.Directory]::Exists($directory)) { continue }
        $dirFull = [IO.Path]::GetFullPath($directory).TrimEnd('\', '/')
        $isProject = ($dirFull -ieq $projectFull) -or $dirFull.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)
        $names = @([IO.Directory]::EnumerateFiles($directory) | ForEach-Object {
            if (!$isProject -or [IO.Path]::GetExtension($_) -in $extensions) {
                [IO.Path]::GetFileName($_)
            }
        })
        [Array]::Sort($names, [StringComparer]::OrdinalIgnoreCase)
        [ordered]@{ path = $directory; names = $names }
    }
    return (Get-NativeBuildFingerprint @($listing))
}

function Get-NativeLibraryPath([string]$Name) {
    if ([IO.Path]::IsPathRooted($Name)) { return $Name }
    foreach ($directory in ($env:LIB -split ';')) {
        if (!$directory) { continue }
        $path = Join-Path $directory $Name
        if ([IO.File]::Exists($path)) { return $path }
    }
    throw "Link library missing from LIB: $Name"
}

function Test-NativeBuildDependencies($Dependencies, [hashtable]$Hashes) {
    if (!$Dependencies) { return $false }
    foreach ($dependency in $Dependencies.PSObject.Properties) {
        if (!$dependency.Value -or (Get-NativeBuildFileHash $dependency.Name $Hashes) -cne $dependency.Value) {
            return $false
        }
    }
    return $true
}

function Invoke-NativeCompile([string]$Source, [string]$Object, [string[]]$Arguments,
                              [hashtable]$Artifacts) {
    $stampPath = "$Object.json"
    $stamp = Get-NativeBuildStamp $stampPath
    $key = Get-NativeBuildFingerprint @($Artifacts.CompileKey, $Source, $Arguments)
    if (!$Artifacts.Rebuild -and $stamp -and $stamp.generation -and $stamp.key -ceq $key -and
        [IO.File]::Exists($Object) -and $stamp.object -ceq (Get-NativeBuildFileHash $Object $Artifacts.Hashes) -and
        (Test-NativeBuildDependencies $stamp.dependencies $Artifacts.Hashes)) {
        return $stamp.generation
    }
    $temporary = Join-Path $Artifacts.Staging ([IO.Path]::GetFileName($Object))
    $depfile = Join-Path $Artifacts.Staging 'dependencies'
    if ([IO.File]::Exists($depfile)) { [IO.File]::Delete($depfile) }
    $dependencyOptions = if ($Artifacts.Compiler -eq 'cl') { '/sourceDependencies', $depfile }
        else { '/clang:-MD', '/clang:-MF', "/clang:$depfile", '/clang:-MT', '/clang:pid_target' }
    $sourceBefore = Get-NativeBuildFileHash $Source $Artifacts.Hashes
    $started = [DateTime]::UtcNow
    $diagnostics = & $Artifacts.Executable @Arguments @dependencyOptions /c $Source "/Fo:$temporary"
    $exitCode = $LASTEXITCODE
    $diagnostics | ForEach-Object { Write-Host $_ }
    if ($exitCode -ne 0) { throw "Compilation failed for $Source (exit $exitCode)." }
    $dependencies = [ordered]@{}
    foreach ($header in (Get-NativeBuildDependencies $depfile $Artifacts.Compiler | Select-Object -Unique)) {
        $path = [IO.Path]::GetFullPath($header)
        if ([IO.File]::GetLastWriteTimeUtc($path) -gt $started) { throw "Compiler input changed during build: $path" }
        $hash = Get-NativeBuildFileHash $path $Artifacts.Hashes
        if (!$hash) { throw "Compiler input disappeared: $path" }
        $dependencies[$path] = $hash
    }
    if (!$dependencies.Contains($Source) -or $sourceBefore -cne (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash) {
        throw "Compiler input changed during build or was omitted from its dependency report: $Source"
    }
    if ($temporary -ine $Object) { Publish-NativeBuildFile $temporary $Object }
    $generation = [Guid]::NewGuid().ToString('N')
    $null = $Artifacts.Hashes.Remove($Object)
    Write-NativeBuildStamp $Artifacts.Staging $stampPath ([ordered]@{
        key = $key; generation = $generation; object = Get-NativeBuildFileHash $Object $Artifacts.Hashes
        dependencies = $dependencies
    })
    ++$Artifacts.Compiled
    return $generation
}

function Invoke-NativeLink([string]$Name, [string[]]$Objects, [string[]]$Generations,
                           [string[]]$Libraries, [hashtable]$Artifacts, [switch]$Dll) {
    $fileName = if ($Dll) { "$Name.dll" } else { "$Name.exe" }
    $file = Join-Path $Artifacts.Directory $fileName
    $importLibrary = if ($Dll) { Join-Path $Artifacts.Objects "$Name.lib" }
    $pdb = Join-Path $Artifacts.Directory "$Name.pdb"
    $stampName = if ($Dll) { "$Name.dll.link.json" } else { "$Name.link.json" }
    $stampPath = Join-Path $Artifacts.Objects $stampName
    $stamp = Get-NativeBuildStamp $stampPath
    $libraryKeys = foreach ($library in $Libraries) {
        $resolved = Get-NativeLibraryPath $library
        @($resolved, (Get-NativeBuildFileHash $resolved $Artifacts.Hashes))
    }
    $key = Get-NativeBuildFingerprint @($Artifacts.LinkKey, $fileName, $Libraries, @($libraryKeys), $Generations)
    if (!$Artifacts.Rebuild -and $stamp -and $stamp.key -ceq $key -and
        [IO.File]::Exists($file) -and $stamp.executable -ceq (Get-NativeBuildFileHash $file $Artifacts.Hashes) -and
        (!$Dll -or ([IO.File]::Exists($importLibrary) -and
            $stamp.importLibrary -ceq (Get-NativeBuildFileHash $importLibrary $Artifacts.Hashes))) -and
        (!$Artifacts.Debug -or ([IO.File]::Exists($pdb) -and
            $stamp.symbols -ceq (Get-NativeBuildFileHash $pdb $Artifacts.Hashes)))) { return }

    $temporary = Join-Path $Artifacts.Staging $fileName
    $temporaryPdb = Join-Path $Artifacts.Staging "$Name.pdb"
    $linker = @($Artifacts.LinkArguments)
    $driver = @($Artifacts.LinkDriver)
    if ($Dll) {
        $temporaryLibrary = Join-Path $Artifacts.Staging "$Name.lib"
        $driver += '/LD'
        $linker += "/IMPLIB:$temporaryLibrary"
    }
    $diagnostics = & $Artifacts.Executable /nologo /MD @driver @Objects @Libraries "/Fe:$temporary" `
        /link "/PDB:$temporaryPdb" "/PDBALTPATH:$pdb" @linker
    $exitCode = $LASTEXITCODE
    $diagnostics | ForEach-Object { Write-Host $_ }
    if ($exitCode -ne 0) { throw "Link failed for $Name (exit $exitCode)." }
    Publish-NativeBuildFile $temporary $file
    if ($Dll -and $temporaryLibrary -ine $importLibrary) {
        Publish-NativeBuildFile $temporaryLibrary $importLibrary
    }
    if ([IO.File]::Exists($temporaryPdb)) { Publish-NativeBuildFile $temporaryPdb $pdb }
    $null = $Artifacts.Hashes.Remove($file)
    $null = $Artifacts.Hashes.Remove($pdb)
    if ($Dll) { $null = $Artifacts.Hashes.Remove($importLibrary) }
    Write-NativeBuildStamp $Artifacts.Staging $stampPath ([ordered]@{
        key = $key; executable = Get-NativeBuildFileHash $file $Artifacts.Hashes
        symbols = if ($Artifacts.Debug) { Get-NativeBuildFileHash $pdb $Artifacts.Hashes } else { '' }
        importLibrary = if ($Dll) { Get-NativeBuildFileHash $importLibrary $Artifacts.Hashes } else { '' }
    })
    ++$Artifacts.Linked
}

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
