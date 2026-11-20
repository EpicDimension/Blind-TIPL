param([string]$SourceRoot=$PSScriptRoot,[string]$OutputDirectory='build/small_power_benchmark',[ValidatePattern('^[A-Za-z0-9_]+$')][string]$Driver='benchmark_small_power_native',[switch]$Sqlite)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$SourceRoot=[IO.Path]::GetFullPath($SourceRoot)
$out=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot $OutputDirectory))
if(!$out.StartsWith(($PSScriptRoot+[IO.Path]::DirectorySeparatorChar),[StringComparison]::OrdinalIgnoreCase)){throw 'Output must remain inside the repository'}
$discovery=@'
import importlib.util,pathlib
p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent
print(p)
print(p.parent/'gmpy2.libs'/'gmp.lib')
print(p.parent/'gmpy2.libs'/'libgmp-10.dll')
'@
$gmpLines=$discovery|& python -B -
if($LASTEXITCODE -ne 0 -or $gmpLines.Count -ne 3){throw 'GMP discovery failed'}
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
$setup = Get-NativeBuildEnvironment -VcVars $VcVars
$saved=@{}
try{
 foreach ($name in $setup.Keys) {
     $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
     [Environment]::SetEnvironmentVariable($name, $setup[$name], 'Process')
 }
 $exe=Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'
 New-Item -ItemType Directory -Force -Path $out|Out-Null
 $includeArgs = @((Get-NativeIncludeArgs $SourceRoot) + (Get-NativeIncludeArgs $PSScriptRoot) | Select-Object -Unique)
 $flags=@('/nologo','/EHsc','/O2','/MD','/W4','/WX','/bigobj','/D_CRT_SECURE_NO_WARNINGS',"/external:I$($gmpLines[0])",'/external:W0') + $includeArgs
 $sqliteLibraries=@();if($Sqlite){$flags+=@('/DD0_SQLITE','/DD0_WINSQLITE');$sqliteLibraries=@('winsqlite3.lib')}
 Push-Location -LiteralPath $out
 try{
  & $exe /nologo /O2 /MD /W4 /WX "/external:I$($gmpLines[0])" /external:W0 @includeArgs /c (Resolve-NativeSourcePath $SourceRoot 'pid.c') /Fo:pid.obj;if($LASTEXITCODE -ne 0){throw 'pid compile failed'}
  foreach($stem in @('d0','l0_control','l0_topology','l0_generic')){& $exe @flags /std:c++17 /c (Resolve-NativeSourcePath $SourceRoot ($stem+'.cpp')) "/Fo:$stem.obj";if($LASTEXITCODE -ne 0){throw "Compile failed: $stem"}}
  & $exe @flags /std:c++17 /c (Resolve-NativeSourcePath $PSScriptRoot ($Driver+'.cpp')) /Fo:driver.obj;if($LASTEXITCODE -ne 0){throw 'Driver compile failed'}
  & $exe /nologo /MD pid.obj d0.obj l0_control.obj l0_topology.obj l0_generic.obj driver.obj $gmpLines[1] @sqliteLibraries "/Fe:$Driver.exe";if($LASTEXITCODE -ne 0){throw 'Link failed'}
  Copy-Item -LiteralPath $gmpLines[2] -Destination (Join-Path $out 'libgmp-10.dll') -Force
 }finally{Pop-Location}
}finally{foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}}
