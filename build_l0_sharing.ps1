param([ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*\.exe$')][string]$OutputName='audit_l0_sharing_native.exe')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$discovery = @'
import importlib.util,pathlib; p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent; print(p); print(p.parent/'gmpy2.libs'/'gmp.lib'); print(p.parent/'gmpy2.libs'/'libgmp-10.dll')
'@
$gmpLines = $discovery | & python -B -
if($LASTEXITCODE -ne 0 -or $gmpLines.Count -ne 3){throw 'GMP discovery failed'}
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
$setup = Get-NativeBuildEnvironment -VcVars $VcVars
$out=Join-Path $PSScriptRoot 'build/l0_sharing_native';New-Item -ItemType Directory -Force -Path $out|Out-Null
foreach($name in @('l0_generic.cpp','audit_l0_sharing_native.cpp','audit_l0_memory_native.cpp')){Copy-Item -LiteralPath (Resolve-NativeSourcePath $PSScriptRoot $name) -Destination $out -Force}
$header=[IO.File]::ReadAllText((Resolve-NativeSourcePath $PSScriptRoot 'l0_generic.hpp')).Replace('class Ledger {','class Ledger { public:').Replace('class Program {','class Program { public:')
[IO.File]::WriteAllText((Join-Path $out 'l0_generic.hpp'),$header,[Text.UTF8Encoding]::new($false))
$saved=@{}
try {
 foreach ($name in $setup.Keys) {
     $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
     [Environment]::SetEnvironmentVariable($name, $setup[$name], 'Process')
 }
 $compilerExe=Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'
 $common=@('/nologo','/std:c++17','/EHsc','/O2','/MD','/W4','/WX','/D_CRT_SECURE_NO_WARNINGS',"/I$out") + @(Get-NativeIncludeArgs $PSScriptRoot) + @("/external:I$($gmpLines[0])",'/external:W0')
 Push-Location -LiteralPath $out
 try {
  & $compilerExe @common (Resolve-NativeSourcePath $PSScriptRoot 'l0_control.cpp') audit_l0_sharing_native.cpp $gmpLines[1] "/Fe:$OutputName"
  if($LASTEXITCODE -ne 0){throw 'Sharing audit compile failed'}
  if(!(Test-Path -LiteralPath 'libgmp-10.dll')){Copy-Item -LiteralPath $gmpLines[2] -Destination 'libgmp-10.dll'}
 }finally{Pop-Location}
}finally{foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}}
