param([ValidateSet('cl','clang')][string]$Compiler='cl',[switch]$Sanitize,
 [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*\.exe$')][string]$OutputName='test_small_power_native.exe',
 [ValidatePattern('^[A-Za-z0-9_]+$')][string]$Driver='test_small_power_native')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
if($Sanitize -and $Compiler -ne 'clang'){throw 'Sanitize requires clang'}
$discovery = @'
import importlib.util,pathlib; p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent; print(p); print(p.parent/'gmpy2.libs'/'gmp.lib'); print(p.parent/'gmpy2.libs'/'libgmp-10.dll')
'@
$gmpLines = $discovery | & python -B -
if($LASTEXITCODE -ne 0 -or $gmpLines.Count -ne 3){throw 'GMP discovery failed'}
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
$setup = Get-NativeBuildEnvironment -VcVars $VcVars
$saved=@{}
try {
 foreach ($name in $setup.Keys) {
     $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
     [Environment]::SetEnvironmentVariable($name, $setup[$name], 'Process')
 }
 $compilerExe=if($Compiler -eq 'clang'){Join-Path $env:VCINSTALLDIR 'Tools/Llvm/x64/bin/clang-cl.exe'}else{Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'}
 $out=Join-Path $PSScriptRoot 'build/small_power_native';New-Item -ItemType Directory -Force -Path $out|Out-Null
 $common=@('/nologo','/std:c++17','/EHsc','/O2','/MD','/W4','/WX','/D_CRT_SECURE_NO_WARNINGS',"/external:I$($gmpLines[0])",'/external:W0') + @(Get-NativeIncludeArgs $PSScriptRoot)
 if($Sanitize){$common+='/fsanitize=address'}
 Push-Location -LiteralPath $out
 try {
  & $compilerExe @common (Resolve-NativeSourcePath $PSScriptRoot ($Driver+'.cpp')) $gmpLines[1] "/Fe:$OutputName"
  if($LASTEXITCODE -ne 0){throw 'Small-power compile failed'}
  if(!(Test-Path -LiteralPath 'libgmp-10.dll')){Copy-Item -LiteralPath $gmpLines[2] -Destination 'libgmp-10.dll'}
  if($Sanitize){$resource=& $compilerExe /clang:-print-resource-dir;Copy-Item -LiteralPath (Join-Path $resource 'lib/windows/clang_rt.asan_dynamic-x86_64.dll') -Destination $out -Force}
 }finally{Pop-Location}
}finally{foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}}
