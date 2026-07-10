#!/usr/bin/env bash
# deploy.sh - Deploy the ESPKey interface to a Raspberry Pi
#
# Installs the ESPKey credential monitoring software to /opt/espkey,
# configures the ESPKey WiFi connection in NetworkManager, and installs
# a systemd service that monitors for captured Wiegand credentials.
#
# Requirements:
#   - Run as root on the target Raspberry Pi (Debian/Ubuntu with NetworkManager)
#   - config.ini must exist in the same directory as this script
#     (copy config.ini.example to config.ini and fill in your values)
#
# Usage:
#   sudo ./deploy.sh
#
# Idempotent: safe to re-run. Existing installation is updated in place.

set -euo pipefail

# ─── Paths ────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${SCRIPT_DIR}/config.ini"
INSTALL_DIR="/opt/espkey"
EXPORTS_DIR="${INSTALL_DIR}/exports"
VENV_DIR="${INSTALL_DIR}/venv"
SERVICE_NAME="espkey-monitor"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
NM_CONN_NAME="espkey-ap"

# Source files to deploy (no venv, no cache, no exports, no credentials)
SOURCE_FILES=(
    espkey.py
    espkey_client.py
    config.py
    log_parser.py
    wiegand.py
    requirements.txt
    config.ini.example
)

# ─── Helpers ──────────────────────────────────────────────────────────

info()    { echo "[INFO]  $*"; }
success() { echo "[OK]    $*"; }
err()     { echo "[ERROR] $*" >&2; exit 1; }

# ─── Preflight ────────────────────────────────────────────────────────

[[ "${EUID}" -eq 0 ]] || err "This script must be run as root (sudo ./deploy.sh)"

[[ -f "${CONFIG_FILE}" ]] || err "config.ini not found at ${CONFIG_FILE}
  Copy config.ini.example to config.ini and fill in your values."

command -v nmcli    >/dev/null 2>&1 || err "nmcli not found — NetworkManager is required"
command -v python3  >/dev/null 2>&1 || err "python3 not found"
command -v systemctl >/dev/null 2>&1 || err "systemctl not found"

# ─── Parse config.ini ────────────────────────────────────────────────
# Minimal bash INI parser — reads [section] key = value pairs.
# Handles blank values and inline # comments.

_ini_get() {
    local file="$1" section="$2" key="$3"
    awk -F '=' -v section="[${section}]" -v key="${key}" '
        /^\[/ { in_section = ($0 == section) }
        in_section && /^[[:space:]]*[^#]/ {
            k = $1; gsub(/^[[:space:]]+|[[:space:]]+$/, "", k)
            if (k == key) {
                val = substr($0, index($0, "=") + 1)
                gsub(/^[[:space:]]+/, "", val)     # strip leading space
                gsub(/[[:space:]]*#.*$/, "", val)  # strip inline comments
                gsub(/[[:space:]]+$/, "", val)     # strip trailing space
                print val
                exit
            }
        }
    ' "${file}"
}

WIFI_SSID="$(_ini_get "${CONFIG_FILE}" wifi ssid)"
WIFI_PASSWORD="$(_ini_get "${CONFIG_FILE}" wifi password)"
WIFI_METRIC="$(_ini_get "${CONFIG_FILE}" wifi route_metric)"
ESPKEY_HOST="$(_ini_get "${CONFIG_FILE}" espkey host)"

[[ -n "${WIFI_SSID}"     ]] || err "[wifi] ssid is not set in config.ini"
[[ -n "${WIFI_PASSWORD}" ]] || err "[wifi] password is not set in config.ini"
[[ -n "${WIFI_METRIC}"   ]] || WIFI_METRIC="200"
[[ -n "${ESPKEY_HOST}"   ]] || ESPKEY_HOST="192.168.4.1"

info "Configuration loaded from ${CONFIG_FILE}"
info "  WiFi SSID:    ${WIFI_SSID}"
info "  Route metric: ${WIFI_METRIC}"
info "  ESPKey host:  ${ESPKEY_HOST}"

# ─── Step 1: Directory structure ──────────────────────────────────────

info "Creating ${INSTALL_DIR} ..."
mkdir -p "${INSTALL_DIR}" "${EXPORTS_DIR}"
success "Directories ready"

# ─── Step 2: Copy source files ────────────────────────────────────────

info "Copying source files to ${INSTALL_DIR} ..."
for f in "${SOURCE_FILES[@]}"; do
    src="${SCRIPT_DIR}/${f}"
    if [[ -f "${src}" ]]; then
        cp "${src}" "${INSTALL_DIR}/${f}"
    else
        echo "  [WARN] ${f} not found in ${SCRIPT_DIR}, skipping"
    fi
done

# Copy config.ini (contains credentials — owned by root, not world-readable)
cp "${CONFIG_FILE}" "${INSTALL_DIR}/config.ini"
chmod 640 "${INSTALL_DIR}/config.ini"

success "Source files copied"

# ─── Step 3: System user ──────────────────────────────────────────────

if ! id espkey >/dev/null 2>&1; then
    info "Creating system user 'espkey' ..."
    useradd --system --no-create-home --shell /usr/sbin/nologin espkey
    success "User 'espkey' created"
else
    info "System user 'espkey' already exists — skipping"
fi

# Set ownership: root owns the install dir; espkey owns only exports
chown -R root:root "${INSTALL_DIR}"
chown -R espkey:espkey "${EXPORTS_DIR}"
chmod 755 "${INSTALL_DIR}"
chmod 750 "${EXPORTS_DIR}"
chmod 644 "${INSTALL_DIR}"/*.py "${INSTALL_DIR}/requirements.txt" 2>/dev/null || true
success "Ownership set"

# ─── Step 4: NetworkManager WiFi profile ──────────────────────────────

info "Configuring WiFi profile '${NM_CONN_NAME}' for SSID '${WIFI_SSID}' ..."

# Remove existing profile of the same name if present (clean recreate)
if nmcli connection show "${NM_CONN_NAME}" >/dev/null 2>&1; then
    info "  Removing existing '${NM_CONN_NAME}' profile ..."
    nmcli connection delete "${NM_CONN_NAME}"
fi

nmcli connection add \
    type wifi \
    con-name "${NM_CONN_NAME}" \
    ifname wlan0 \
    ssid "${WIFI_SSID}" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "${WIFI_PASSWORD}" \
    connection.autoconnect yes \
    connection.autoconnect-priority 10 \
    ipv4.method auto \
    ipv4.route-metric "${WIFI_METRIC}" \
    ipv6.method ignore

success "WiFi profile '${NM_CONN_NAME}' created — will auto-connect when '${WIFI_SSID}' is visible"

# ─── Step 5: Python venv and dependencies ─────────────────────────────

info "Creating Python virtual environment at ${VENV_DIR} ..."
python3 -m venv "${VENV_DIR}"

info "Installing Python dependencies ..."
"${VENV_DIR}/bin/pip" install --quiet --upgrade pip
"${VENV_DIR}/bin/pip" install --quiet -r "${INSTALL_DIR}/requirements.txt"

# venv owned by root — espkey user only needs to execute, not write
chown -R root:root "${VENV_DIR}"
success "Python venv ready"

# ─── Step 6: systemd service ──────────────────────────────────────────

info "Writing systemd service unit ${SERVICE_FILE} ..."

cat > "${SERVICE_FILE}" << EOF
[Unit]
Description=ESPKey Wiegand credential monitor
Documentation=https://github.com/YOUR_ORG/YOUR_REPO
# Start after NetworkManager is up. The service will retry on failure,
# so it is fine if wlan0 is not yet connected to the ESPKey AP at boot.
After=network.target NetworkManager.service
Wants=network.target

[Service]
Type=simple
User=espkey
WorkingDirectory=${INSTALL_DIR}
ExecStart=${VENV_DIR}/bin/python espkey.py --host ${ESPKEY_HOST} monitor
# Restart on any failure with a 10s back-off.
# This handles the ESPKey AP being temporarily unreachable (device off, out of range).
Restart=on-failure
RestartSec=10
# Log to journal under the identifier 'espkey-monitor'
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${SERVICE_NAME}

[Install]
WantedBy=multi-user.target
EOF

chmod 644 "${SERVICE_FILE}"
success "Service unit written"

# ─── Step 7: Enable service ───────────────────────────────────────────

info "Reloading systemd and enabling ${SERVICE_NAME} ..."
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
success "${SERVICE_NAME} enabled (will start on next boot or manual 'systemctl start ${SERVICE_NAME}')"

# ─── Done ─────────────────────────────────────────────────────────────

echo ""
echo "════════════════════════════════════════════════════════════"
echo "  Deployment complete"
echo "════════════════════════════════════════════════════════════"
echo ""
echo "  WiFi profile:  ${NM_CONN_NAME} → ${WIFI_SSID}"
echo "  Install dir:   ${INSTALL_DIR}"
echo "  Service:       ${SERVICE_NAME} (enabled, not yet started)"
echo ""
echo "  Next steps:"
echo "    # Start the monitor now (Pi must be in range of the ESPKey AP):"
echo "    systemctl start ${SERVICE_NAME}"
echo ""
echo "    # Watch live output:"
echo "    journalctl -u ${SERVICE_NAME} -f"
echo ""
echo "    # Check WiFi connection status:"
echo "    nmcli device status"
echo "    ip addr show wlan0"
echo ""
