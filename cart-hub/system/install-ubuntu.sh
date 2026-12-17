#!/usr/bin/env bash
set -euo pipefail

# Team 118 Cart Hub Provisioning Script for Ubuntu 24.04 LTS Server
if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root: sudo bash install-ubuntu.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

echo "[1/7] Installing system packages (kiosk, FFmpeg, Python venv, USB media, exFAT, ADB, iFuse)..."
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  cage chromium-browser wayland-protocols \
  ffmpeg python3 python3-venv python3-pip \
  android-tools-adb exfatprogs udisks2 \
  libimobiledevice-utils ifuse usbmuxd \
  rfkill avahi-daemon

echo "[2/7] Disabling unattended-upgrades for competition stability..."
systemctl disable --now unattended-upgrades || true

echo "[3/7] Ensuring carthub system user & persistent ADB RSA keys..."
if ! id -u carthub >/dev/null 2>&1; then
  useradd -m -s /bin/bash -G plugdev,video,render,audio carthub
fi
CARTHUB_UID="$(id -u carthub)"
CARTHUB_GID="$(id -g carthub)"
mkdir -p /opt/mars /etc/carthub /var/lib/frc-carthub /var/log/frc-carthub /var/lib/lockdown /home/carthub/.android
chmod 755 /var/lib/lockdown
chown -R carthub:carthub /var/lib/frc-carthub /var/log/frc-carthub /home/carthub/.android
if [[ ! -f /home/carthub/.android/adbkey ]]; then
  su -s /bin/bash carthub -c "adb keygen /home/carthub/.android/adbkey"
fi

echo "[4/7] Bootstrapping /opt/mars Python virtualenv..."
if [[ ! -d /opt/mars/.venv ]]; then
  python3 -m venv /opt/mars/.venv
fi
if [[ -f "${REPO_ROOT}/shared/pyproject.toml" && -f "${REPO_ROOT}/cart-hub/backend/pyproject.toml" ]]; then
  /opt/mars/.venv/bin/pip install --no-input --upgrade pip
  /opt/mars/.venv/bin/pip install --no-input -e "${REPO_ROOT}/shared" -e "${REPO_ROOT}/cart-hub/backend"
fi

echo "[5/7] Installing sysctl, udev, and systemd units..."
install -m 644 "${SCRIPT_DIR}/sysctl/99-carthub-no-forward.conf" /etc/sysctl.d/99-carthub-no-forward.conf
sysctl --system
sed -e "s/uid=1000/uid=${CARTHUB_UID}/g" -e "s/gid=1000/gid=${CARTHUB_GID}/g" \
  "${SCRIPT_DIR}/udev/99-carthub-media.rules" > /etc/udev/rules.d/99-carthub-media.rules
chmod 644 /etc/udev/rules.d/99-carthub-media.rules
udevadm control --reload-rules

install -m 644 "${SCRIPT_DIR}/systemd/carthub-rfkill.service" /etc/systemd/system/carthub-rfkill.service
install -m 644 "${SCRIPT_DIR}/systemd/carthub-backend.service" /etc/systemd/system/carthub-backend.service
install -m 644 "${SCRIPT_DIR}/systemd/carthub-kiosk.service" /etc/systemd/system/carthub-kiosk.service

if [[ ! -f /etc/carthub/config.yaml ]]; then
  cp "${SCRIPT_DIR}/../backend/config.example.yaml" /etc/carthub/config.yaml
  sed -i \
    -e 's|data_dir: ./data/cart_hub|data_dir: /var/lib/frc-carthub|' \
    -e 's|log_dir: null|log_dir: /var/log/frc-carthub|' \
    -e "s|frontend_dist_dir: null|frontend_dist_dir: ${REPO_ROOT}/cart-hub/frontend/dist|" \
    /etc/carthub/config.yaml
fi

echo "[6/7] Checking netplan template..."
echo "NOTE: Inspect 'ip link' and copy ${SCRIPT_DIR}/netplan/99-team118-carthub.yaml to /etc/netplan/ with your exact NIC name."

echo "[7/7] Enabling services..."
systemctl daemon-reload
systemctl enable --now carthub-rfkill.service
systemctl enable carthub-backend.service carthub-kiosk.service

echo "Provisioning complete."
