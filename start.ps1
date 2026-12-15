# Start a repository-local PinEye workbench on Windows PowerShell or PowerShell 7.
param([switch]$Check)
$ErrorActionPreference = 'Stop'
# Isolated Python ignores PYTHONUTF8. Set UTF-8 explicitly for redirected console output.
$RootDir = $PSScriptRoot
$ReleaseVersion = '1.0.0'
$EnvPython = Join-Path $RootDir '.venv\Scripts\python.exe'
if ((Test-Path -LiteralPath $EnvPython -PathType Leaf) -and
    -not (Test-Path -LiteralPath (Join-Path $RootDir '.venv\pyvenv.cfg') -PathType Leaf)) {
    throw '.venv contains an interpreter without a virtual-environment configuration.'
}
$WheelName = "pineye-$ReleaseVersion-py3-none-any.whl"
$Package = $null
foreach ($File in @((Join-Path $RootDir $WheelName), (Join-Path $RootDir "dist\$WheelName"))) {
    if (Test-Path -LiteralPath $File -PathType Leaf) { $Package = $File; break }
}
if (-not $Package -and (Test-Path -LiteralPath (Join-Path $RootDir 'pyproject.toml'))) {
    $Package = $RootDir
}
$VersionProbe = 'import sys,pineye,yaml;from importlib.metadata import version;sys.exit(not (sys.version_info >= (3,10) and pineye.__version__ == version(sys.argv[2]) == sys.argv[1]))'
Push-Location -LiteralPath $RootDir
try {
    $Installed = $false
    if (Test-Path -LiteralPath $EnvPython -PathType Leaf) {
        & $EnvPython -I -X utf8 -B -c $VersionProbe $ReleaseVersion pineye 2>$null
        $Installed = $LASTEXITCODE -eq 0
    }
    if (-not $Installed) {
        $Interpreter = $null
        foreach ($Name in @($EnvPython, 'py', 'python', 'python3')) {
            $Command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue
            if (-not $Command) { continue }
            $Prefix = @()
            if ($Name -eq 'py') { $Prefix = @('-3') }
            & $Command.Source @Prefix -I -X utf8 -c 'import sys;sys.exit(sys.version_info < (3,10))' 2>$null
            if ($LASTEXITCODE -eq 0) { $Interpreter = $Command.Source; break }
        }
        if (-not $Interpreter) { throw 'PinEye requires Python 3.10 or newer.' }
        if (-not $Package) { throw "Missing $WheelName or a PinEye source checkout." }
        if ($Check) {
            $ModulePath = $Package
            if ($Package -eq $RootDir) { $ModulePath = Join-Path $RootDir 'src' }
            Write-Host "Checking the supplied release with $Interpreter (no install)."
            $DoctorProbe = @'
import sys, tempfile, zipfile
module_path = sys.argv[1]
if module_path.endswith('.whl'):
    staging = tempfile.TemporaryDirectory()
    with zipfile.ZipFile(module_path) as wheel:
        wheel.extractall(staging.name)
    module_path = staging.name
sys.path.insert(0, module_path)
try:
    import pineye, yaml
except ImportError as exc:
    sys.exit(f'Diagnostic dependency unavailable: {exc}. Run start.ps1 to install it locally.')
if pineye.__version__ != sys.argv[2]:
    sys.exit(f'Expected PinEye {sys.argv[2]}, found {pineye.__version__}.')
from pineye.cli import main
sys.exit(main(['doctor']))
'@
            & $Interpreter @Prefix -I -X utf8 -B -c $DoctorProbe $ModulePath $ReleaseVersion
            exit $LASTEXITCODE
        }
        if (-not (Test-Path -LiteralPath $EnvPython -PathType Leaf)) {
            & $Interpreter @Prefix -m venv (Join-Path $RootDir '.venv')
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        $PipArgs = @('--find-links', $RootDir)
        $Dist = Join-Path $RootDir 'dist'
        if (Test-Path -LiteralPath $Dist -PathType Container) { $PipArgs += @('--find-links', $Dist) }
        & $EnvPython -I -X utf8 -m pip install --disable-pip-version-check @PipArgs $Package
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $EnvPython -I -X utf8 -c $VersionProbe $ReleaseVersion pineye
        if ($LASTEXITCODE -ne 0) { throw 'Installed PinEye version check failed.' }
    }
    & $EnvPython -I -X utf8 -B -m pineye doctor
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (-not $Check) {
        & $EnvPython -I -X utf8 -B -m pineye serve --open
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}
