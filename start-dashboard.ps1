$ErrorActionPreference = 'Stop'
$appDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$statusUrl = 'http://127.0.0.1:8765/api/status'
$dashboardUrl = 'http://127.0.0.1:8765/'

function Test-Sunspot {
    try {
        $result = Invoke-RestMethod -Uri $statusUrl -TimeoutSec 2
        return ($null -ne $result.status -and $null -ne $result.results)
    }
    catch {
        return $false
    }
}

if (-not (Test-Sunspot)) {
    $python = Join-Path $appDirectory '.venv\Scripts\pythonw.exe'
    Start-Process -FilePath $python -ArgumentList 'dashboard.py' -WorkingDirectory $appDirectory -WindowStyle Hidden
    $ready = $false
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        Start-Sleep -Milliseconds 500
        if (Test-Sunspot) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        Write-Host 'Sunspot could not start. Check whether port 8765 is in use and follow the setup instructions in README.md.'
        exit 1
    }
}

Start-Process $dashboardUrl
