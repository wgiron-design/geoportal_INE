<#
.SYNOPSIS
    Respaldo automatizado de PostgreSQL/PostGIS, GeoServer Data Dir y purga de sesiones expiradas.
.DESCRIPTION
    Programar en el Programador de Tareas de Windows (ej. diariamente a las 02:00 AM).
    Lee credenciales desde .env en la raíz del proyecto.
#>
param(
    [string]$BackupRoot = "C:\Backups\Geoportal_INE",
    [string]$GeoServerDataDir = "C:\GeoServer\data_dir",
    [int]$RetentionDays = 14
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $ProjectRoot ".env"

if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]+)=(.*)$') {
            $val = $Matches[2].Trim().Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($Matches[1].Trim(), $val, "Process")
        }
    }
}

$DbHost = if ($env:DB_HOST) { $env:DB_HOST } else { "127.0.0.1" }
$DbPort = if ($env:DB_PORT) { $env:DB_PORT } else { "5433" }
$DbName = if ($env:DB_NAME) { $env:DB_NAME } else { "geoportal" }
$DbUser = if ($env:DB_ADMIN_USER) { $env:DB_ADMIN_USER } else { "postgres" }
$env:PGPASSWORD = $env:DB_ADMIN_PASSWORD

if (-not $env:PGPASSWORD) {
    throw "DB_ADMIN_PASSWORD no definido en .env"
}

$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$DestDir = Join-Path $BackupRoot $Stamp
New-Item -ItemType Directory -Path $DestDir -Force | Out-Null

try {
    # 1. Respaldo lógico comprimido de PostGIS
    $DumpFile = Join-Path $DestDir "${DbName}_${Stamp}.dump"
    Write-Host "[1/3] Ejecutando pg_dump -> $DumpFile"
    & pg_dump -h $DbHost -p $DbPort -U $DbUser -F c -Z 6 -f $DumpFile $DbName
    if ($LASTEXITCODE -ne 0) { throw "pg_dump falló con código $LASTEXITCODE" }

    # 2. Respaldo de GEOSERVER_DATA_DIR (workspaces y estilos)
    if (Test-Path $GeoServerDataDir) {
        $GsZip = Join-Path $DestDir "geoserver_data_${Stamp}.zip"
        Write-Host "[2/3] Comprimiendo GeoServer data_dir -> $GsZip"
        Compress-Archive -Path (Join-Path $GeoServerDataDir "*") -DestinationPath $GsZip -CompressionLevel Optimal
    } else {
        Write-Warning "GeoServerDataDir no encontrado en $GeoServerDataDir; omitiendo."
    }

    # 3. Purga de sesiones expiradas en auth.portal_sessions
    Write-Host "[3/3] Purgando sesiones expiradas en auth.portal_sessions..."
    & psql -h $DbHost -p $DbPort -U $DbUser -d $DbName -c "DELETE FROM auth.portal_sessions WHERE expires_at < NOW() OR (is_revoked = TRUE AND last_activity < NOW() - INTERVAL '24 hours');"
    if ($LASTEXITCODE -ne 0) { throw "psql falló con código $LASTEXITCODE" }

    # 4. Política de retención
    $Cutoff = (Get-Date).AddDays(-$RetentionDays)
    Get-ChildItem -Path $BackupRoot -Directory | Where-Object { $_.LastWriteTime -lt $Cutoff } | Remove-Item -Recurse -Force

    Write-Host "[OK] Respaldo completado en $DestDir"
} finally {
    $env:PGPASSWORD = ""
}
