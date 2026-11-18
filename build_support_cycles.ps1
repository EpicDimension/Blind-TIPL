param([ValidateSet('cl','clang')][string]$Compiler='cl',[switch]$Sanitize)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
if($Sanitize){throw 'Allocation audit must use the release allocator'}
$discovery=@'
import importlib.util,pathlib
p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent
print(p)
print(p.parent/'gmpy2.libs'/'gmp.lib')
print(p.parent/'gmpy2.libs'/'libgmp-10.dll')
'@
$gmpLines=$discovery | & python -B -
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
 $exe=if($Compiler -eq 'clang'){Join-Path $env:VCINSTALLDIR 'Tools/Llvm/x64/bin/clang-cl.exe'}else{Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'}
 $out=Join-Path $PSScriptRoot 'build/support_cycles_native';New-Item -ItemType Directory -Force -Path $out|Out-Null
 $common=@('/nologo','/std:c++17','/EHsc','/O2','/MD','/W4','/WX','/D_CRT_SECURE_NO_WARNINGS',"/external:I$($gmpLines[0])",'/external:W0') + @(Get-NativeIncludeArgs $PSScriptRoot)
 if($Sanitize){$common+=@('/fsanitize=address')}
 Push-Location -LiteralPath $out
 try{
  foreach($stem in @('l0_control','l0_generic','benchmark_support_cycles_native')){& $exe @common /c (Resolve-NativeSourcePath $PSScriptRoot ($stem+'.cpp')) "/Fo:$stem.obj";if($LASTEXITCODE -ne 0){throw "Compile failed: $stem"}}
  $link=@('/nologo','/MD','l0_control.obj','l0_generic.obj','benchmark_support_cycles_native.obj',$gmpLines[1],'/Fe:benchmark_support_cycles_native.exe')
  if($Sanitize){$link+=@('/fsanitize=address')}
  & $exe @link;if($LASTEXITCODE -ne 0){throw 'Link failed'}
  $runtime=Join-Path $out 'libgmp-10.dll';if(!(Test-Path -LiteralPath $runtime)){Copy-Item -LiteralPath $gmpLines[2] -Destination $runtime}
  if($Sanitize){$resource=& $exe /clang:-print-resource-dir;Copy-Item -LiteralPath (Join-Path $resource 'lib/windows/clang_rt.asan_dynamic-x86_64.dll') -Destination $out -Force}
 }finally{Pop-Location}
}finally{foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}}
