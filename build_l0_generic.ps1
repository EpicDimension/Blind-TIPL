param([ValidateSet('cl','clang')][string]$Compiler='cl',[switch]$Sanitize,
 [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*\.exe$')][string]$OutputName='test_l0_generic_native.exe')
$ErrorActionPreference='Stop'
if($Sanitize -and $Compiler -ne 'clang'){throw 'Sanitize requires clang'}
$gmpLines=& python -B -c "import importlib.util,pathlib; p=pathlib.Path(importlib.util.find_spec('gmpy2').origin).parent; print(p); print(p.parent/'gmpy2.libs'/'gmp.lib'); print(p.parent/'gmpy2.libs'/'libgmp-10.dll')"
if($LASTEXITCODE -ne 0 -or $gmpLines.Count -ne 3){throw 'GMP discovery failed'}
$gmp=@{include=$gmpLines[0];library=$gmpLines[1];runtime=$gmpLines[2]}
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC/Auxiliary/Build/vcvars64.bat'
$setup=& $env:ComSpec /d /c "call `"$vcvars`" >nul && set"
if($LASTEXITCODE -ne 0){throw 'Compiler setup failed'}
$saved=@{}
try {
 foreach($line in $setup){$p=$line -split '=',2;if($p.Count -eq 2 -and $p[0]){$saved[$p[0]]=[Environment]::GetEnvironmentVariable($p[0],'Process');[Environment]::SetEnvironmentVariable($p[0],$p[1],'Process')}}
 $compilerExe=if($Compiler -eq 'clang'){Join-Path $env:VCINSTALLDIR 'Tools/Llvm/x64/bin/clang-cl.exe'}else{Join-Path $env:VCToolsInstallDir 'bin/Hostx64/x64/cl.exe'}
 $out=Join-Path $PSScriptRoot 'build/l0_generic_native';New-Item -ItemType Directory -Force -Path $out|Out-Null
 $common=@('/nologo','/std:c++17','/EHsc','/O2','/MD','/W4','/WX','/D_CRT_SECURE_NO_WARNINGS',"/external:I$($gmp.include)",'/external:W0')
 if($Sanitize){$common+=@('/fsanitize=address')}
 Push-Location -LiteralPath $out
 try{
  foreach($stem in @('l0_control','l0_generic','test_l0_generic_native')){& $compilerExe @common /c (Join-Path $PSScriptRoot ($stem+'.cpp')) "/Fo:$stem.obj";if($LASTEXITCODE -ne 0){throw "Compile failed: $stem"}}
  & $compilerExe /nologo /MD $(if($Sanitize){'/fsanitize=address'}) l0_control.obj l0_generic.obj test_l0_generic_native.obj $gmp.library "/Fe:$OutputName"
  if($LASTEXITCODE -ne 0){throw 'Link failed'}
  $runtime=Join-Path $out 'libgmp-10.dll';if(!(Test-Path -LiteralPath $runtime)){Copy-Item -LiteralPath $gmp.runtime -Destination $runtime}
  if($Sanitize){$resource=& $compilerExe /clang:-print-resource-dir;Copy-Item -LiteralPath (Join-Path $resource 'lib/windows/clang_rt.asan_dynamic-x86_64.dll') -Destination $out -Force}
 }finally{Pop-Location}
}finally{foreach($key in $saved.Keys){[Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')}}
