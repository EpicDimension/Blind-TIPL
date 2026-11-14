<# Build census tooling, not the production entry point. #>
[CmdletBinding()]
param([switch]$ReuseExisting,
 [ValidatePattern('^[A-Za-z0-9_]+$')][string]$Driver='census_l0_u64')
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
if(!$ReuseExisting){& (Join-Path $root 'build.ps1') -D0 -NoSqlite -OutputName census64-build-base.exe;if($LASTEXITCODE -ne 0){throw 'Base build failed'}}
$stem=if($ReuseExisting){'d0-nosqlite-final'}else{'census64-build-base'}
$objects=@('pid','d0','l0_control','l0_topology','l0_generic')|ForEach-Object{Join-Path $root "build/$stem-$_.obj"}
foreach($object in $objects){if(!(Test-Path -LiteralPath $object -PathType Leaf)){throw "Missing object: $object"}}
$gmp=@'
import importlib.util,pathlib
p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent
print(p)
print(p.parent/'gmpy2.libs'/'gmp.lib')
'@ | & python -B -
if($LASTEXITCODE -ne 0 -or $gmp.Count -ne 2){throw 'GMP discovery failed'}
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
$setup=& $env:ComSpec /d /c "call `"$vcvars`" >nul && set"
if($LASTEXITCODE -ne 0){throw 'Compiler setup failed'}
$saved=@{}
try{
 foreach($line in $setup){$pair=$line -split '=',2;if($pair.Count -eq 2 -and $pair[0]){$saved[$pair[0]]=[Environment]::GetEnvironmentVariable($pair[0],'Process');[Environment]::SetEnvironmentVariable($pair[0],$pair[1],'Process')}}
 $compiler=Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'
 Push-Location -LiteralPath (Join-Path $root 'build')
 try{
  & $compiler /nologo /std:c++17 /EHsc /O2 /MD /W4 /D_CRT_SECURE_NO_WARNINGS "/external:I$($gmp[0])" /external:W0 /c (Join-Path $root ($Driver+'.cpp')) "/Fo:$Driver.obj"
  if($LASTEXITCODE -ne 0){throw 'Census compilation failed'}
  & $compiler /nologo /MD "$Driver.obj" @objects $gmp[1] winsqlite3.lib "/Fe:$Driver.exe"
  if($LASTEXITCODE -ne 0){throw 'Census link failed'}
 }finally{Pop-Location}
}finally{foreach($name in $saved.Keys){[Environment]::SetEnvironmentVariable($name,$saved[$name],'Process')}}
