<# The classifier shares the census build but omits l0_generic.obj. #>
[CmdletBinding()]
param([switch]$ReuseExisting)

$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'census_l0_u64_build.ps1') -Driver census_l0_u64_classify -ReuseExisting:$ReuseExisting
