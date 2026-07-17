#!/bin/bash
#
# Third Umpire - Factory Provisioning Script
# Run this script before shipping devices to customers
#
# Usage:
#   Production: sudo ./factory/provision_device.sh
#   Local:      BACKEND_URL="http://172.16.0.122:9002" sudo -E ./factory/provision_device.sh
#

set -e  # Exit on error

echo ""
echo "🏭========================================🏭"
echo "   Third Umpire Factory Provisioning"
echo "🏭========================================🏭"
echo ""

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Configuration
# Use BACKEND_URL from environment if provided, otherwise use production default
BACKEND_URL="${BACKEND_URL:-http://91.108.111.201:9002}"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Extract host from BACKEND_URL for dashboard URL
if [[ "$BACKEND_URL" =~ http://([^:]+) ]]; then
    BACKEND_HOST="${BASH_REMATCH[1]}"
    # Use port 5173 for local (Vite dev server), 3000 for production
    if [ "$BACKEND_HOST" = "91.108.111.201" ]; then
        DASHBOARD_URL="http://${BACKEND_HOST}:3000"
    else
        DASHBOARD_URL="http://${BACKEND_HOST}:5173"
    fi
else
    DASHBOARD_URL="http://91.108.111.201:3000"
fi

echo "📂 Project directory: $PROJECT_DIR"
echo ""
echo "🔧 Backend URL: $BACKEND_URL"
if [ "$BACKEND_URL" != "http://91.108.111.201:9002" ]; then
    echo -e "${YELLOW}   (Using custom BACKEND_URL from environment)${NC}"
fi
echo ""

# Step 1: Get Hardware UUID
echo "🔍 Step 1: Extracting hardware UUID..."
cd "$PROJECT_DIR"

UUID=$(python3 factory/get_uno_q_uuid.py 2>/dev/null | head -1 || echo "")

if [ -z "$UUID" ]; then
    echo -e "${RED}❌ Failed to get hardware UUID${NC}"
    echo "   Make sure WiFi adapter is connected"
    exit 1
fi

echo -e "${GREEN}✅ Device UUID: $UUID${NC}"
echo ""

# Step 2: Test backend connectivity
echo "📡 Step 2: Testing backend connectivity..."
if curl -s --connect-timeout 5 "$BACKEND_URL/health" > /dev/null 2>&1 || \
   curl -s --connect-timeout 5 "$BACKEND_URL/api/v1/health" > /dev/null 2>&1; then
    echo -e "${GREEN}✅ Backend reachable${NC}"
    BACKEND_ONLINE=true
else
    echo -e "${YELLOW}⚠️  Backend not reachable - device will register on first boot${NC}"
    echo "   Backend URL: $BACKEND_URL"
    BACKEND_ONLINE=false
fi
echo ""

# Step 3: Register device with backend
echo "📝 Step 3: Registering device with backend..."

if [ "$BACKEND_ONLINE" = true ]; then
    RESPONSE=$(curl -s -X POST "$BACKEND_URL/api/v1/heartbeat" \
      -H "Content-Type: application/json" \
      -d "{
        \"hardware_uuid\": \"$UUID\",
        \"status\": \"pending\",
        \"metrics\": {
          \"cpu_usage\": 0,
          \"ram_usage\": {\"percent\": 0}
        }
      }" 2>/dev/null || echo '{"error":"Connection failed"}')
    
    if echo "$RESPONSE" | grep -q '"status":"ok"'; then
        echo -e "${GREEN}✅ Device registered successfully${NC}"
    elif echo "$RESPONSE" | grep -q 'error'; then
        echo -e "${YELLOW}⚠️  Registration failed - device will auto-register on boot${NC}"
        ERROR_MSG=$(echo "$RESPONSE" | grep -o '"error":"[^"]*"' | cut -d'"' -f4 || echo "Unknown")
        echo "   Error: $ERROR_MSG"
    else
        echo -e "${YELLOW}⚠️  Backend response unclear - proceeding anyway${NC}"
    fi
else
    echo -e "${YELLOW}⚠️  Skipping registration (backend offline)${NC}"
    echo "   Device will auto-register on first boot"
fi
echo ""

# Step 4: Create minimal device config
echo "⚙️  Step 4: Creating device configuration..."

mkdir -p "$PROJECT_DIR/config"

cat > "$PROJECT_DIR/config/device_config.json" << EOF
{
  "device": {
    "hardware_uuid": "$UUID",
    "name": "Third Umpire Device"
  },
  "backend": {
    "url": "$BACKEND_URL",
    "api_version": "v1"
  },
  "services": {
    "heartbeat": {
      "enabled": true,
      "interval_seconds": 60
    },
    "analytics": {
      "enabled": true,
      "interval_seconds": 3600,
      "batch_size": 10
    },
    "video_summary": {
      "enabled": true,
      "interval_hours": 3,
      "max_duration_minutes": 60
    },
    "webrtc": {
      "enabled": true,
      "signaling_url": "wss://91.108.111.201:5002"
    }
  },
  "storage": {
    "base_path": "/home/arduino/third_umpire_data",
    "max_storage_gb": 10,
    "cleanup_enabled": true
  },
  "logging": {
    "level": "INFO",
    "file": "logs/device.log",
    "max_bytes": 10485760,
    "backup_count": 5
  }
}
EOF

echo -e "${GREEN}✅ Configuration created${NC}"
echo ""

# Step 5: Print summary
echo "📋========================================📋"
echo "   PROVISIONING COMPLETE"
echo "📋========================================📋"
echo ""
echo -e "${GREEN}Device UUID:${NC} $UUID"
echo -e "${GREEN}Backend URL:${NC} $BACKEND_URL"
echo -e "${GREEN}Config File:${NC} config/device_config.json"
echo ""
echo "✅ Device is ready to ship!"
echo ""
echo "📦 Next Steps:"
echo "   1. Ship device to customer"
echo "   2. Customer powers on device"
echo "   3. Device auto-starts and sends heartbeat"
echo "   4. Manager claims device via web dashboard"
echo "   5. Manager configures DVR credentials"
echo "   6. Device auto-configures and starts processing"
echo ""
echo "🔗 Dashboard URL: $DASHBOARD_URL"
echo ""
