# Repair J.E.A.N. dependencies with no questions, then check them again.
# A required check that is still failing is shown once.
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ManifestPath = Join-Path $PSScriptRoot "dependencies.json"

function Test-Python312([string]$Exe, [string[]]$Prefix) {
    try {
        $out = & $Exe @Prefix -c "import sys; print(sys.version_info[0], sys.version_info[1])"
        if ($LASTEXITCODE -ne 0) { return $false }
        $parts = @($out.Trim().Split(" ", [System.StringSplitOptions]::RemoveEmptyEntries))
        return ([int]$parts[0] -gt 3) -or (($parts[0] -eq "3") -and ([int]$parts[1] -ge 12))
    } catch {
        return $false
    }
}

function Show-PythonFailure([string]$Detail) {
    $text = @"
J.E.A.N. could not repair a required dependency.

Python 3.12 or newer
  Check still failing: $Detail
  What to do: Install Python 3.12 or newer from https://www.python.org/downloads/ and include the py launcher. Then start J.E.A.N. again.
"@
    Write-Output $text
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($text, "J.E.A.N.") | Out-Null
    exit 1
}

$pythonExe = $null
$pythonPrefix = @()
$pyLauncher = Join-Path $env:SystemRoot "py.exe"
if ((Test-Path $pyLauncher) -and (Test-Python312 $pyLauncher @("-3"))) {
    $pythonExe = $pyLauncher
    $pythonPrefix = @("-3")
}
if (-not $pythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and (Test-Python312 $cmd.Source @())) {
        $pythonExe = $cmd.Source
    }
}
if (-not $pythonExe) {
    $localPython = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    if ((Test-Path $localPython) -and (Test-Python312 $localPython @())) {
        $pythonExe = $localPython
    }
}

if (-not $pythonExe) {
    $manifest = Get-Content -Raw -Encoding utf8 $ManifestPath | ConvertFrom-Json
    $pythonDep = $manifest.dependencies | Where-Object { $_.id -eq "python" } | Select-Object -First 1
    $spec = $pythonDep.repair.windows
    $dest = Join-Path $env:TEMP "python-3.12.10-amd64.exe"
    try {
        Invoke-WebRequest -Uri $spec.url -OutFile $dest -UseBasicParsing
    } catch {
        Show-PythonFailure "the Python installer could not be downloaded."
    }
    $hash = (Get-FileHash -Algorithm SHA256 $dest).Hash.ToLower()
    if ($hash -ne $spec.sha256) {
        Show-PythonFailure "the Python installer checksum did not match."
    }
    $installer = Start-Process -FilePath $dest -ArgumentList @($spec.args) -Wait -PassThru
    if ($installer.ExitCode -ne 0) {
        Show-PythonFailure "the Python installer exited with code $($installer.ExitCode)."
    }
    $localPython = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    if ((Test-Path $localPython) -and (Test-Python312 $localPython @())) {
        $pythonExe = $localPython
        $pythonPrefix = @()
    } elseif ((Test-Path $pyLauncher) -and (Test-Python312 $pyLauncher @("-3"))) {
        $pythonExe = $pyLauncher
        $pythonPrefix = @("-3")
    }
}

if (-not $pythonExe) {
    Show-PythonFailure "Python 3.12 or newer was not found after setup tried to install it."
}

$heal = Join-Path $PSScriptRoot "heal.py"
& $pythonExe @pythonPrefix $heal --root $Root
$code = $LASTEXITCODE
if ($code -ne 0) {
    $errFile = Join-Path $env:LOCALAPPDATA "JEAN\heal-error.txt"
    $message = "J.E.A.N. could not repair a required dependency."
    if (Test-Path $errFile) {
        $message = Get-Content -Raw -Encoding utf8 $errFile
    }
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($message, "J.E.A.N.") | Out-Null
}
exit $code
