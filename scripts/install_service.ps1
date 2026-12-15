<#
.SYNOPSIS
    Registra Geoportal INE como servicio persistente de Windows usando NSSM con --workers 1.
.DESCRIPTION
    Requiere ejecutar PowerShell como Administrador y tener nssm.exe en el PATH.
#>
param(
    [string]$ServiceName = "GeoportalINE",
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "No se encontró entorno virtual en $VenvPython. Crea primero: python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt"
}

$Nssm = Get-Command nssm -ErrorAction SilentlyContinue
if (-not $Nssm) {
    throw "No se encontró nssm.exe en el PATH. Descárgalo desde https://nssm.cc/ y agrégalo al PATH."
}

$LogDir = Join-Path $ProjectDir "logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

& nssm install $ServiceName $VenvPython "-m uvicorn server:app --host 127.0.0.1 --port 3000 --workers 1"
& nssm set $ServiceName AppDirectory $ProjectDir
& nssm set $ServiceName DisplayName "Geoportal Institucional INE (FastAPI)"
& nssm set $ServiceName Description "Servidor web del Geoportal INE (PostGIS + GeoServer)"
& nssm set $ServiceName Start SERVICE_AUTO_START
& nssm set $ServiceName AppStdout (Join-Path $LogDir "service_stdout.log")
& nssm set $ServiceName AppStderr (Join-Path $LogDir "service_stderr.log")
& nssm set $ServiceName AppRotateFiles 1
& nssm set $ServiceName AppRotateBytes 5242880

Write-Host "[OK] Servicio '$ServiceName' registrado. Inícialo con: nssm start $ServiceName"
