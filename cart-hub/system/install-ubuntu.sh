#!/usr/bin/env bash
set -euo pipefail

# Team 118 Cart Hub Provisioning Script for Ubuntu 24.04 LTS Server
if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root: sudo bash install-ubuntu.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "[1/7] Installing system packages (kiosk, USB media, exFAT, ADB, iFuse)..."
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  cage chromium-browser wayland-protocols \
  android-tools-adb exfatprogs udisks2 \
  libimobiledevice-utils ifuse usbmuxd \
  rfkill avahi-daemon

echo "[2/7] Disabling unattended-upgrades for competition stability..."
systemctl disable --now unattended-upgrades || true

echo "[3/7] Ensuring carthub system user & persistent ADB RSA keys..."
if ! id -u carthub >/dev/null 2>&1; then
  useradd -m -s /bin/bash -G plugdev,video,render,audio carthub
fi
mkdir -p /etc/carthub /var/lib/frc-carthub /var/lib/lockdown /home/carthub/.android
chmod 755 /var/lib/lockdown
chown -R carthub:carthub /var/lib/frc-carthub /home/carthub/.android
if [[ ! -f /home/carthub/.android/adbkey ]]; then
  su - carthub -c "adb keygen /home/carthub/.android/adbkey"
fi

echo "[4/7] Installing sysctl, udev, and systemd units..."
install -m 644 "${SCRIPT_DIR}/sysctl/99-carthub-no-forward.conf" /etc/sysctl.d/99-carthub-no-forward.conf
sysctl --system
install -m 644 "${SCRIPT_DIR}/udev/99-carthub-media.rules" /etc/udev/rules.d/99-carthub-media.rules
udevadm control --reload-rules

install -m 644 "${SCRIPT_DIR}/systemd/carthub-rfkill.service" /etc/systemd/system/carthub-rfkill.service
install -m 644 "${SCRIPT_DIR}/systemd/carthub-backend.service" /etc/systemd/system/carthub-backend.service
install -m 644 "${SCRIPT_DIR}/systemd/carthub-kiosk.service" /etc/systemd/system/carthub-kiosk.service

if [[ ! -f /etc/carthub/config.yaml ]]; then
  cp "${SCRIPT_DIR}/../backend/config.example.yaml" /etc/carthub/config.yaml
  sed -i 's|data_dir: ./data/cart_hub|data_dir: /var/lib/frc-carthub|' /etc/carthub/config.yaml
fi

echo "[5/7] Checking netplan template..."
echo "NOTE: Inspect 'ip link' and copy ${SCRIPT_DIR}/netplan/99-team118-carthub.yaml to /etc/netplan/ with your exact NIC names."

echo "[6/7] Enabling services..."
systemctl daemon-reload
systemctl enable --now carthub-rfkill.service
systemctl enable carthub-backend.service carthub-kiosk.service

echo "[7/7] Provisioning complete."
