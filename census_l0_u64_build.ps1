<# Build census tooling, not the production entry point. #>
[CmdletBinding()]
param([switch]$ReuseExisting,
 [ValidatePattern('^[A-Za-z0-9_]+$')][string]$Driver='census_l0_u64')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$root=$PSScriptRoot
$buildRoot = Join-Path $root 'build'
New-NativeBuildDirectory $buildRoot
if ($ReuseExisting) {
    $nativeDir = Get-NativeBuildDirectory -Root $root -Compiler cl -NoSqlite
    if (!(Test-Path -LiteralPath $nativeDir -PathType Container)) {
        throw "Missing no-SQLite build: $nativeDir. Run without -ReuseExisting first."
    }
    New-NativeBuildDirectory $nativeDir
    $native = [pscustomobject]@{ Directory = $nativeDir; Lock = (Enter-NativeBuildLock $nativeDir) }
} else {
    $native = & (Join-Path $root 'build.ps1') -D0 -NoSqlite -PassThru -KeepLock
}
$gmp=@'
import importlib.util,pathlib
p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent
libraries=p.parent/'gmpy2.libs'
print(p)
print(libraries/'gmp.lib')
print(libraries/'libgmp-10.dll')
'@
$saved = @{}
$censusLock = $null
$staging = $null
$buildDir = Join-Path $buildRoot 'census-l0-u64'
try{
 $stems = @('pid','d0','l0_control','l0_topology')
 # The classifier includes l0_generic.cpp directly to access its local readers.
 if ($Driver -ne 'census_l0_u64_classify') { $stems += 'l0_generic' }
 $objects = $stems | ForEach-Object { Join-Path $native.Directory ".native-objects/$_.obj" }
 foreach ($object in $objects) {
     if (!(Test-Path -LiteralPath $object -PathType Leaf)) { throw "Missing object: $object" }
 }
 $gmp = $gmp | & python -B -
 if ($LASTEXITCODE -ne 0 -or $gmp.Count -ne 3) { throw 'GMP discovery failed' }
 $runtime = $gmp[2]
 $runtimeName = Split-Path -Leaf $runtime
 $nativeRuntime = Join-Path $native.Directory $runtimeName
 $hashes = @{}
 $runtimeHash = Get-NativeBuildFileHash $runtime $hashes
 if (!$runtimeHash -or ![IO.File]::Exists($gmp[1]) -or
     $runtimeHash -cne (Get-NativeBuildFileHash $nativeRuntime $hashes)) {
     throw 'GMP does not match the no-SQLite build. Check the GMP installation and run without -ReuseExisting.'
 }
 $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
 if (!(Test-Path -LiteralPath $vswhere -PathType Leaf)) { throw "Visual Studio locator missing: $vswhere" }
 $installation = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
 if ($LASTEXITCODE -ne 0 -or !$installation) { throw 'Visual Studio C++ tools not found' }
 $vcvars = Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
 $setup = Get-NativeBuildEnvironment -VcVars $vcvars
 foreach ($name in $setup.Keys) {
     $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
     [Environment]::SetEnvironmentVariable($name, $setup[$name], 'Process')
 }
 $compiler=Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'
 New-NativeBuildDirectory $buildDir
 $censusLock = Enter-NativeBuildLock $buildDir
 $staging = Join-Path $buildDir ('staging-' + [Guid]::NewGuid().ToString('N'))
 New-NativeBuildDirectory $staging
 Push-Location -LiteralPath $staging
 try{
  $includeArgs = Get-NativeIncludeArgs $root
  & $compiler /nologo /std:c++17 /EHsc /O2 /MD /W4 /bigobj /D_CRT_SECURE_NO_WARNINGS @includeArgs "/external:I$($gmp[0])" /external:W0 /c (Resolve-NativeSourcePath $root ($Driver+'.cpp')) "/Fo:$Driver.obj"
  if($LASTEXITCODE -ne 0){throw 'Census compilation failed'}
  & $compiler /nologo /MD "$Driver.obj" @objects $gmp[1] winsqlite3.lib "/Fe:$Driver.exe"
  if($LASTEXITCODE -ne 0){throw 'Census link failed'}
  $destination = Join-Path $buildDir $runtimeName
  if ($runtimeHash -cne (Get-NativeBuildFileHash $destination $hashes)) {
      $runtimeCopy = Join-Path $staging $runtimeName
      [IO.File]::Copy($nativeRuntime, $runtimeCopy)
      Publish-NativeBuildFile $runtimeCopy $destination
  }
  Publish-NativeBuildFile (Join-Path $staging "$Driver.obj") (Join-Path $buildDir "$Driver.obj")
  Publish-NativeBuildFile (Join-Path $staging "$Driver.exe") (Join-Path $buildDir "$Driver.exe")
  Write-Host "Built: $(Join-Path $buildDir "$Driver.exe")"
 }finally{Pop-Location}
}finally{
 try {
     if ($staging) { Remove-NativeBuildStaging $staging $buildDir 'staging-' }
 } finally {
     if ($censusLock) { $censusLock.Dispose() }
     $native.Lock.Dispose()
     foreach($name in $saved.Keys){[Environment]::SetEnvironmentVariable($name,$saved[$name],'Process')}
 }
}
