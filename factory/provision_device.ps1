# Third Umpire - Factory Provisioning Script (PowerShell)
# Run this script before shipping devices to customers
# Usage:
#   Production: .\factory\provision_device.ps1
#   Local:      $env:BACKEND_URL="http://172.16.0.122:9002"; .\factory\provision_device.ps1

$ErrorActionPreference = "Stop"

Write-Host ""
Write-Host "🏭========================================🏭" -ForegroundColor Cyan
Write-Host "   Third Umpire Factory Provisioning" -ForegroundColor Cyan
Write-Host "🏭========================================🏭" -ForegroundColor Cyan
Write-Host ""

# Configuration
# Use BACKEND_URL from environment if provided, otherwise use production default
if ([string]::IsNullOrWhiteSpace($env:BACKEND_URL)) {
    $BACKEND_URL = "http://91.108.111.201:9002"
} else {
    $BACKEND_URL = $env:BACKEND_URL
}
$PROJECT_DIR = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

# Extract host from BACKEND_URL for dashboard URL
if ($BACKEND_URL -match "http://([^:]+)") {
    $BACKEND_HOST = $matches[1]
    # Use port 5173 for local (Vite dev server), 3000 for production
    if ($BACKEND_HOST -eq "91.108.111.201") {
        $DASHBOARD_URL = "http://${BACKEND_HOST}:3000"
    } else {
        $DASHBOARD_URL = "http://${BACKEND_HOST}:5173"
    }
} else {
    $DASHBOARD_URL = "http://91.108.111.201:3000"
}

Write-Host "📂 Project directory: $PROJECT_DIR" -ForegroundColor Gray
Write-Host ""
Write-Host "🔧 Backend URL: $BACKEND_URL" -ForegroundColor Gray
if ($BACKEND_URL -ne "http://91.108.111.201:9002") {
    Write-Host "   (Using custom BACKEND_URL from environment)" -ForegroundColor Yellow
}
Write-Host ""

# Step 1: Get Hardware UUID
Write-Host "🔍 Step 1: Extracting hardware UUID..." -ForegroundColor Yellow

$UUID_SCRIPT = Join-Path $PROJECT_DIR "factory\get_uno_q_uuid.py"
$UUID = python $UUID_SCRIPT 2>$null | Select-Object -First 1

if ([string]::IsNullOrWhiteSpace($UUID) -or $UUID -like "*Error*" -or $UUID -like "*❌*") {
    Write-Host "❌ Failed to get hardware UUID" -ForegroundColor Red
    Write-Host "   Make sure WiFi adapter is connected" -ForegroundColor Yellow
    exit 1
}

# Clean UUID (remove any extra text)
$UUID = ($UUID -replace ".*(TU-UNOQ-[A-F0-9]+).*", '$1').Trim()

if (-not $UUID -or $UUID -notmatch "^TU-UNOQ-") {
    Write-Host "❌ Invalid UUID format: $UUID" -ForegroundColor Red
    exit 1
}

Write-Host "✅ Device UUID: $UUID" -ForegroundColor Green
Write-Host ""

# Step 2: Test backend connectivity
Write-Host "📡 Step 2: Testing backend connectivity..." -ForegroundColor Yellow

try {
    $healthCheck = Invoke-WebRequest -Uri "$BACKEND_URL/health" -Method Get -TimeoutSec 5 -ErrorAction SilentlyContinue
    $BACKEND_ONLINE = $true
    Write-Host "✅ Backend reachable" -ForegroundColor Green
} catch {
    try {
        $healthCheck = Invoke-WebRequest -Uri "$BACKEND_URL/api/v1/health" -Method Get -TimeoutSec 5 -ErrorAction SilentlyContinue
        $BACKEND_ONLINE = $true
        Write-Host "✅ Backend reachable" -ForegroundColor Green
    } catch {
        $BACKEND_ONLINE = $false
        Write-Host "⚠️  Backend not reachable - device will register on first boot" -ForegroundColor Yellow
        Write-Host "   Backend URL: $BACKEND_URL" -ForegroundColor Gray
    }
}
Write-Host ""

# Step 3: Register device with backend
Write-Host "📝 Step 3: Registering device with backend..." -ForegroundColor Yellow

if ($BACKEND_ONLINE) {
    $body = @{
        hardware_uuid = $UUID
        status = "pending"
        metrics = @{
            cpu_usage = 0
            ram_usage = @{
                percent = 0
            }
        }
    } | ConvertTo-Json -Depth 10
    
    try {
        $response = Invoke-RestMethod -Uri "$BACKEND_URL/api/v1/heartbeat" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 10
        
        if ($response.status -eq "ok") {
            Write-Host "✅ Device registered successfully" -ForegroundColor Green
        } else {
            Write-Host "⚠️  Registration failed - device will auto-register on boot" -ForegroundColor Yellow
            Write-Host "   Response: $($response | ConvertTo-Json)" -ForegroundColor Gray
        }
    } catch {
        Write-Host "⚠️  Registration failed - device will auto-register on boot" -ForegroundColor Yellow
        Write-Host "   Error: $($_.Exception.Message)" -ForegroundColor Gray
    }
} else {
    Write-Host "⚠️  Skipping registration (backend offline)" -ForegroundColor Yellow
    Write-Host "   Device will auto-register on first boot" -ForegroundColor Gray
}
Write-Host ""

# Step 4: Create minimal device config
Write-Host "⚙️  Step 4: Creating device configuration..." -ForegroundColor Yellow

$configDir = Join-Path $PROJECT_DIR "config"
if (-not (Test-Path $configDir)) {
    New-Item -ItemType Directory -Path $configDir | Out-Null
}

$configPath = Join-Path $configDir "device_config.json"

$config = @{
    device = @{
        hardware_uuid = $UUID
        name = "Third Umpire Device"
    }
    backend = @{
        url = $BACKEND_URL
        api_version = "v1"
    }
    services = @{
        heartbeat = @{
            enabled = $true
            interval_seconds = 60
        }
        analytics = @{
            enabled = $true
            interval_seconds = 3600
            batch_size = 10
        }
        video_summary = @{
            enabled = $true
            interval_hours = 3
            max_duration_minutes = 60
        }
        webrtc = @{
            enabled = $true
            signaling_url = "wss://91.108.111.201:5002"
        }
    }
    storage = @{
        base_path = "/home/arduino/third_umpire_data"
        max_storage_gb = 10
        cleanup_enabled = $true
    }
    logging = @{
        level = "INFO"
        file = "logs/device.log"
        max_bytes = 10485760
        backup_count = 5
    }
} | ConvertTo-Json -Depth 10

$config | Out-File -FilePath $configPath -Encoding utf8 -NoNewline

Write-Host "✅ Configuration created" -ForegroundColor Green
Write-Host ""

# Step 5: Print summary
Write-Host "📋========================================📋" -ForegroundColor Cyan
Write-Host "   PROVISIONING COMPLETE" -ForegroundColor Cyan
Write-Host "📋========================================📋" -ForegroundColor Cyan
Write-Host ""
Write-Host "Device UUID: " -NoNewline
Write-Host $UUID -ForegroundColor Green
Write-Host "Backend URL: " -NoNewline
Write-Host $BACKEND_URL -ForegroundColor Green
Write-Host "Config File: " -NoNewline
Write-Host "config/device_config.json" -ForegroundColor Green
Write-Host ""
Write-Host "✅ Device is ready to ship!" -ForegroundColor Green
Write-Host ""
Write-Host "📦 Next Steps:" -ForegroundColor Cyan
Write-Host "   1. Ship device to customer"
Write-Host "   2. Customer powers on device"
Write-Host "   3. Device auto-starts and sends heartbeat"
Write-Host "   4. Manager claims device via web dashboard"
Write-Host "   5. Manager configures DVR credentials"
Write-Host "   6. Device auto-configures and starts processing"
Write-Host ""
Write-Host "🔗 Dashboard URL: $DASHBOARD_URL" -ForegroundColor Cyan
Write-Host ""
