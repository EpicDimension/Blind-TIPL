param([string]$Stem='test_plan_prefix_activity')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'build_tools.ps1')
$discovery = @'
import importlib.util,json,pathlib; p=pathlib.Path(importlib.util.find_spec("gmpy2").origin).parent; print(json.dumps({"include":str(p),"library":str(p.parent/"gmpy2.libs"/"gmp.lib"),"runtime":str(p.parent/"gmpy2.libs"/"libgmp-10.dll")}))
'@
$gmpPaths = $discovery | & python -B -
if ($LASTEXITCODE -ne 0) { throw 'GMP discovery failed' }
$gmpPaths = $gmpPaths | ConvertFrom-Json
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$installation=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$vcvars=Join-Path $installation 'VC\Auxiliary\Build\vcvars64.bat'
$setup = Get-NativeBuildEnvironment -VcVars $VcVars
$savedEnvironment=@{}
try {
foreach ($name in $setup.Keys) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $setup[$name], 'Process')
}
$compiler=Join-Path $env:VCToolsInstallDir 'bin\Hostx64\x64\cl.exe'
$out=Join-Path $PSScriptRoot 'build/plan_prefix_activity'
New-Item -ItemType Directory -Force -Path $out|Out-Null
$includeArgs = Get-NativeIncludeArgs $PSScriptRoot
& $compiler /nologo /std:c++17 /EHsc /O2 /MD /W4 @includeArgs "/external:I$($gmpPaths.include)" /external:W0 (Resolve-NativeSourcePath $PSScriptRoot ($Stem+'.cpp')) "/Fo$(Join-Path $out ($Stem+'.obj'))" "/Fe$(Join-Path $out ($Stem+'.exe'))" $gmpPaths.library
if($LASTEXITCODE -ne 0){throw 'Standalone module compilation failed'}
$runtime=Join-Path $out 'libgmp-10.dll'
if(!(Test-Path -LiteralPath $runtime)){Copy-Item -LiteralPath $gmpPaths.runtime -Destination $runtime}
} finally {
    foreach($name in $savedEnvironment.Keys){[Environment]::SetEnvironmentVariable($name,$savedEnvironment[$name],'Process')}
}
