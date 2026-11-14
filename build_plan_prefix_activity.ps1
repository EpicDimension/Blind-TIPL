param([string]$Stem='test_plan_prefix_activity')
$ErrorActionPreference='Stop'
$gmpPaths=(& python -B -c 'import importlib.util,json,pathlib; p=pathlib.Path(importlib.util.find_spec("gmpy2").origin).parent; print(json.dumps({"include":str(p),"library":str(p.parent/"gmpy2.libs"/"gmp.lib"),"runtime":str(p.parent/"gmpy2.libs"/"libgmp-10.dll")}))')|ConvertFrom-Json
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC\Auxiliary\Build\vcvars64.bat'
$setup=& $env:ComSpec /d /c "call `"$vcvars`" >nul && set"
if($LASTEXITCODE -ne 0){throw 'Compiler environment failed'}
$savedEnvironment=@{}
try {
foreach($line in $setup){$p=$line -split '=',2;if($p.Count -eq 2 -and $p[0]){$savedEnvironment[$p[0]]=[Environment]::GetEnvironmentVariable($p[0],'Process');[Environment]::SetEnvironmentVariable($p[0],$p[1],'Process')}}
$compiler=Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\cl.exe'
$out=Join-Path $PSScriptRoot 'build/plan_prefix_activity'
New-Item -ItemType Directory -Force -Path $out|Out-Null
& $compiler /nologo /std:c++17 /EHsc /O2 /MD /W4 "/external:I$($gmpPaths.include)" /external:W0 (Join-Path $PSScriptRoot ($Stem+'.cpp')) "/Fo$(Join-Path $out ($Stem+'.obj'))" "/Fe$(Join-Path $out ($Stem+'.exe'))" $gmpPaths.library
if($LASTEXITCODE -ne 0){throw 'Standalone module compilation failed'}
$runtime=Join-Path $out 'libgmp-10.dll'
if(!(Test-Path -LiteralPath $runtime)){Copy-Item -LiteralPath $gmpPaths.runtime -Destination $runtime}
} finally {
    foreach($name in $savedEnvironment.Keys){[Environment]::SetEnvironmentVariable($name,$savedEnvironment[$name],'Process')}
}
