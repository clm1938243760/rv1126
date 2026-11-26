#!/usr/bin/env bash
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${DEST:-/opt/gadget-msc-printer}"
CONFIG_DIR=/etc/gadget-msc-printer
DATA_DIR=/var/lib/gadget-msc-printer
UPDATER_CONFIG_DIR=/etc/jvlei-updater
UPDATER_DATA_DIR=/var/lib/jvlei-updater
UPDATER_ROOT=/usr/local/libexec/jvlei-updater
ENABLE_SERVICES="${ENABLE_SERVICES:-1}"
START_SERVICES="${START_SERVICES:-1}"
INSTALL_K2B_USB0_OVERLAY="${INSTALL_K2B_USB0_OVERLAY:-auto}"

for value_name in ENABLE_SERVICES START_SERVICES; do
  value="${!value_name}"
  if [[ "$value" != "0" && "$value" != "1" ]]; then
    echo "ERROR: $value_name must be 0 or 1" >&2
    exit 2
  fi
done

if [[ "$INSTALL_K2B_USB0_OVERLAY" != "auto" \
  && "$INSTALL_K2B_USB0_OVERLAY" != "0" \
  && "$INSTALL_K2B_USB0_OVERLAY" != "1" ]]; then
  echo "ERROR: INSTALL_K2B_USB0_OVERLAY must be auto, 0 or 1" >&2
  exit 2
fi

if [[ ! -s "$SRC/portal/portal/dist/index.html" ]]; then
  echo "ERROR: Vue production bundle is missing: $SRC/portal/portal/dist/index.html" >&2
  echo "Build it on the development PC before installing." >&2
  exit 1
fi

if [[ "${INSTALL_PACKAGES:-1}" == "1" ]] && command -v apt-get >/dev/null 2>&1; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3 python3-venv python3-yaml python3-pil python3-aiohttp \
    dosfstools util-linux ghostscript libgxps-utils openssl device-tree-compiler \
    network-manager dnsmasq-base iptables ipp-usb \
    cups cups-client cups-filters printer-driver-brlaser \
    printer-driver-pxljr printer-driver-foo2zjs \
    openprinting-ppds foomatic-db-compressed-ppds
fi

HBPL_DECODER="$SRC/third_party/foo2zjs-hbpl/bin/linux-arm64/hbpldecode"
HBPL_DECODER_SHA256=25c2f178941f1f88bf5cfc87cdec36f05372ecbf7b8fd240ed00d2ce093251e5
DDST_DECODER="$SRC/third_party/foo2zjs-ddst/bin/linux-arm64/ddstdecode"
DDST_DECODER_SHA256=63f8154d45a1debd8c7ed68a1c23abaed1c18178cb3575ec490f0d5851646cd0
OPL_DECODER="$SRC/third_party/foo2zjs-opl/bin/linux-arm64/opldecode"
OPL_DECODER_SHA256=86061fb03f723d9f465bb2c777213455a4cdcbfdf2141d56526dca68a56030c0
SLX_DECODER="$SRC/third_party/foo2zjs-slx/bin/linux-arm64/slxdecode"
SLX_DECODER_SHA256=03eaa5afb30e78220f941aa7ee0b02224e2b4813d8504f2bc73167c1aa3b7665
BRLASER_DECODER="$SRC/third_party/brlaser-brdecode/bin/linux-arm64/brdecode"
BRLASER_DECODER_SHA256=48fc35456f4be5eb61014e6b584a336637ed28bdfbd66a25a6926a5a1ecf8d27
if [[ "$(uname -m)" == "aarch64" ]]; then
  ACTUAL_HBPL_SHA256="$(sha256sum "$HBPL_DECODER" | awk '{print $1}')"
  if [[ "$ACTUAL_HBPL_SHA256" != "$HBPL_DECODER_SHA256" ]]; then
    echo "ERROR: audited HBPL decoder SHA-256 mismatch" >&2
    exit 1
  fi
  install -D -m 0755 "$HBPL_DECODER" /usr/local/libexec/jvlei-prn-decoders/hbpldecode

  ACTUAL_DDST_SHA256="$(sha256sum "$DDST_DECODER" | awk '{print $1}')"
  if [[ "$ACTUAL_DDST_SHA256" != "$DDST_DECODER_SHA256" ]]; then
    echo "ERROR: audited DDST decoder SHA-256 mismatch" >&2
    exit 1
  fi
  install -D -m 0755 "$DDST_DECODER" /usr/local/libexec/jvlei-prn-decoders/ddstdecode

  ACTUAL_OPL_SHA256="$(sha256sum "$OPL_DECODER" | awk '{print $1}')"
  if [[ "$ACTUAL_OPL_SHA256" != "$OPL_DECODER_SHA256" ]]; then
    echo "ERROR: audited OPL decoder SHA-256 mismatch" >&2
    exit 1
  fi
  install -D -m 0755 "$OPL_DECODER" /usr/local/libexec/jvlei-prn-decoders/opldecode

  ACTUAL_SLX_SHA256="$(sha256sum "$SLX_DECODER" | awk '{print $1}')"
  if [[ "$ACTUAL_SLX_SHA256" != "$SLX_DECODER_SHA256" ]]; then
    echo "ERROR: audited SLX decoder SHA-256 mismatch" >&2
    exit 1
  fi
  install -D -m 0755 "$SLX_DECODER" /usr/local/libexec/jvlei-prn-decoders/slxdecode

  ACTUAL_BRLASER_SHA256="$(sha256sum "$BRLASER_DECODER" | awk '{print $1}')"
  if [[ "$ACTUAL_BRLASER_SHA256" != "$BRLASER_DECODER_SHA256" ]]; then
    echo "ERROR: audited Brother decoder SHA-256 mismatch" >&2
    exit 1
  fi
  install -D -m 0755 "$BRLASER_DECODER" /usr/local/libexec/jvlei-prn-decoders/brdecode
fi

if ! command -v gpcl6 >/dev/null 2>&1 && ! command -v pcl6 >/dev/null 2>&1; then
  cat >&2 <<'EOF'
WARNING: GhostPCL is not installed. MSC, PDF, PostScript, image and text handling
will work, but raw PCL/PCL XL print jobs cannot be converted to PDF yet.
Install GhostPCL only through the separately reviewed internal-test procedure after
reviewing the AGPL/commercial license terms. The helper is not shipped in production
company update packages.
EOF
fi
if ! command -v xpstopdf >/dev/null 2>&1 && ! command -v gxps >/dev/null 2>&1; then
  cat >&2 <<'EOF'
WARNING: No XPS converter is installed. XPS/OpenXPS jobs will be retained as
PRN but cannot be converted to PDF. Install libgxps-utils or use the gxps
fallback after reviewing the corresponding license terms.
EOF
fi
if [[ ! -x /usr/lib/cups/filter/pwgtopdf ]]; then
  cat >&2 <<'EOF'
WARNING: /usr/lib/cups/filter/pwgtopdf is missing. CUPS/PWG Raster and Apple URF
jobs will be identified and retained as PRN but cannot be converted to PDF. Install a
cups-filters package that provides the standard CUPS filter.
EOF
fi
ESCAPY_WHEELHOUSE="$SRC/third_party/escapy-arm64-wheelhouse"
if ! command -v escapy >/dev/null 2>&1 && [[ -d $ESCAPY_WHEELHOUSE ]]; then
  "$SRC/scripts/install_escapy.sh" --accept-agpl "$ESCAPY_WHEELHOUSE"
fi
if ! command -v escapy >/dev/null 2>&1; then
  cat >&2 <<'EOF'
WARNING: EscaPy is not installed. ESC/P and ESC/P2 jobs will be identified and
retained as PRN but cannot be converted to PDF. EscaPy uses AGPL-3.0-or-later
or a commercial license and must be reviewed and installed separately.
EOF
fi

mkdir -p "$DEST" "$CONFIG_DIR" "$DATA_DIR"
cp -a "$SRC"/. "$DEST"/
rm -rf "$DEST/portal/portal/node_modules"
find "$DEST/scripts" -type f -name '*.sh' -exec chmod 755 {} +

APP_VERSION="$(python3 - <<PY
from pathlib import Path
for line in Path('$SRC/pyproject.toml').read_text(encoding='utf-8').splitlines():
    if line.strip().startswith('version') and '=' in line:
        print(line.split('=', 1)[1].strip().strip('"'))
        break
PY
)"
UPDATER_RELEASE="$UPDATER_ROOT/releases/$APP_VERSION"
mkdir -p "$UPDATER_RELEASE" "$UPDATER_CONFIG_DIR" "$UPDATER_DATA_DIR"
rm -rf "$UPDATER_RELEASE/jvlei_update"
cp -a "$SRC/src/jvlei_update" "$UPDATER_RELEASE/jvlei_update"
ln -sfn "$UPDATER_RELEASE" "$UPDATER_ROOT/current.next"
mv -Tf "$UPDATER_ROOT/current.next" "$UPDATER_ROOT/current"
if [[ ! -s "$UPDATER_CONFIG_DIR/config.yaml" ]]; then
  install -m 0640 "$SRC/updater.example.yaml" "$UPDATER_CONFIG_DIR/config.yaml"
fi
python3 - "$UPDATER_CONFIG_DIR/config.yaml" "$SRC/updater.example.yaml" <<'PY'
from pathlib import Path
import os
import sys
import tempfile
import yaml

path = Path(sys.argv[1])
defaults = yaml.safe_load(Path(sys.argv[2]).read_text(encoding="utf-8")) or {}
current = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
if not isinstance(current, dict):
    current = {}
legacy_center = str(current.get("center_url", "")).strip()
for key in (
    "agent_id",
    "token_file",
    "public_key_file",
    "check_interval_seconds",
    "max_backoff_seconds",
    "install_policy",
):
    current.pop(key, None)
for key, value in defaults.items():
    current.setdefault(key, value)
if legacy_center in {"", "https://update.example.invalid"} or ":9444" in legacy_center:
    current["center_url"] = defaults["center_url"]
current["allow_unsigned_packages"] = True
current["health_url"] = defaults["health_url"]
text = yaml.safe_dump(current, allow_unicode=True, sort_keys=False)
fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temp_name, 0o640)
    os.replace(temp_name, path)
except Exception:
    try:
        os.unlink(temp_name)
    except FileNotFoundError:
        pass
    raise
PY

K2B_OVERLAY_SELECTED=0
BOARD_MODEL="$(tr -d '\0' </proc/device-tree/model 2>/dev/null || true)"
if [[ "$INSTALL_K2B_USB0_OVERLAY" == "1" \
  || ( "$INSTALL_K2B_USB0_OVERLAY" == "auto" && "$BOARD_MODEL" == *"KICKPI K2B"* ) ]]; then
  K2B_OVERLAY_SELECTED=1
  if [[ -f /boot/armbianEnv.txt ]]; then
    "$DEST/scripts/k2b_usb0_peripheral_overlay.sh" install
  elif [[ "$INSTALL_K2B_USB0_OVERLAY" == "1" ]]; then
    echo "ERROR: forced K2B USB0 overlay installation requires /boot/armbianEnv.txt" >&2
    exit 1
  else
    echo "WARNING: K2B detected but /boot/armbianEnv.txt is missing; USB0 overlay was not installed." >&2
  fi
fi

if [[ ! -s "$CONFIG_DIR/config.yaml" ]]; then
  install -m 0640 "$DEST/config.example.yaml" "$CONFIG_DIR/config.yaml"
fi

if [[ -s "$SRC/assets/driver-pack-public.pem" \
  && ! -e "$CONFIG_DIR/driver-pack-public.pem" ]]; then
  install -m 0644 "$SRC/assets/driver-pack-public.pem" "$CONFIG_DIR/driver-pack-public.pem"
fi

python3 - "$CONFIG_DIR/config.yaml" <<'PY'
from pathlib import Path
import os
import sys
import tempfile
import yaml

path = Path(sys.argv[1])
data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
web = data.setdefault("web", {})
web.setdefault("username", "tejian01")
web.setdefault("password", "change-me-before-deploy")
web.setdefault("session_hours", 8)
web.setdefault("static_dir", "/opt/gadget-msc-printer/portal/portal/dist")
if int(web.get("port", 8443)) == 8443:
    web["port"] = 443
web.setdefault("compatibility_port", 8443)
hotspot = data.setdefault("hotspot", {})
hotspot.setdefault("device", "wlan1")
hotspot.setdefault("connection_name", "gmp-hotspot")
hotspot.setdefault("ssid", "JVLEI-Gateway")
hotspot.setdefault("password", "change-me-before-deploy")
hotspot.setdefault("autostart", False)
hotspot.setdefault("idle_timeout_minutes", 30)
if hotspot.get("address") in {None, "", "192.168.50.1/24"}:
    hotspot["address"] = "192.168.0.1/24"
upload = data.setdefault("upload", {})
upload.setdefault("hospital_code", "tejian01")
upload.setdefault("deduplicate", True)
company_update = data.setdefault("company_update", {})
company_update.setdefault("hospital_id", "")
company_update.setdefault("hospital_area_code", "")
company_update.setdefault("hospital_area_id", "")
company_update.setdefault("dept_code", "")
company_update.setdefault("dept_id", "")
msc = data.setdefault("msc", {})
msc.setdefault("deduplicate", bool(upload["deduplicate"]))
msc.setdefault("auto_delete", False)
msc.setdefault("restore_protected_files", True)
msc.setdefault("protected_files", [])
msc.setdefault("protected_seed_dir", "/var/lib/gadget-msc-printer/msc_protected")
printer = data.setdefault("printer", {})
printer.setdefault("driver_profile", "universal")
printer["usb_vendor_id"] = "0x0525"
printer["usb_product_id"] = "0xa4a8"
printer["usb_manufacturer"] = "JVLEI"
commands = {
    "universal": "PJL,PCL,PCLXL,POSTSCRIPT,RAW",
    "pcl": "PJL,PCL,PCLXL,RAW",
    "postscript": "PJL,POSTSCRIPT,RAW",
    "raw": "RAW",
}.get(printer["driver_profile"], "PJL,PCL,PCLXL,POSTSCRIPT,RAW")
product = str(printer.get("usb_product", "K2B USB Printer"))
printer["usb_pnp_string"] = f"MFG:JVLEI;MDL:{product};DES:{product};CMD:{commands};CLS:PRINTER;"
physical = data.setdefault("physical_printer", {})
physical.setdefault("enabled", False)
physical.setdefault("auto_print", False)
physical.setdefault("queue_name", "Physical_Printer")
physical.setdefault("device_uri", "")
physical.setdefault("driver_profile", "hp_laserjet_m401_pcl6")
physical.setdefault("page_size", "A4")
physical.setdefault("resolution", "600dpi")
physical.setdefault("copies", 1)
physical.setdefault("set_default", True)
physical.setdefault("state_db", "/var/lib/gadget-msc-printer/state/physical_print_jobs.sqlite3")
physical.setdefault("poll_interval_seconds", 0.5)
physical.setdefault("file_stable_seconds", 2)
physical.setdefault("retry_interval_seconds", 60)
physical.setdefault("max_attempts", 3)
text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
try:
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temp_name, 0o640)
    os.replace(temp_name, path)
except Exception:
    try:
        os.unlink(temp_name)
    except FileNotFoundError:
        pass
    raise
PY

python3 -m venv --system-site-packages "$DEST/.venv"
VENV_SITE_PACKAGES="$("$DEST/.venv/bin/python" -c 'import site; print(site.getsitepackages()[0])')"
printf '%s\n' "$DEST/src" >"$VENV_SITE_PACKAGES/jvlei_gateway.pth"
"$DEST/scripts/generate_tls_cert.sh" "$CONFIG_DIR/tls.crt" "$CONFIG_DIR/tls.key"

install -m 0644 "$DEST/systemd/gadget-mode.service" /etc/systemd/system/gadget-mode.service
install -m 0644 "$DEST/systemd/gadget-collector.service" /etc/systemd/system/gadget-collector.service
install -m 0644 "$DEST/systemd/gadget-web.service" /etc/systemd/system/gadget-web.service
install -m 0644 "$DEST/systemd/jvlei-updater.service" /etc/systemd/system/jvlei-updater.service
systemctl daemon-reload

if [[ "$ENABLE_SERVICES" == "1" || "$START_SERVICES" == "1" ]]; then
  systemctl disable --now usb-gadget.service 2>/dev/null || true
  systemctl mask usb-gadget.service 2>/dev/null || true
  systemctl disable --now gadget-msc.service gadget-hp-printer.service 2>/dev/null || true
  rm -f /etc/systemd/system/gadget-msc.service /etc/systemd/system/gadget-hp-printer.service
fi

if [[ "$ENABLE_SERVICES" == "1" ]]; then
  systemctl enable cups.service gadget-mode.service gadget-collector.service gadget-web.service jvlei-updater.service
fi

if [[ "$START_SERVICES" == "1" ]]; then
  systemctl restart cups.service
  systemctl restart gadget-mode.service
  systemctl restart gadget-collector.service
  systemctl restart gadget-web.service
  systemctl restart jvlei-updater.service
fi

echo "Installed to $DEST"
echo "Configuration: https://$(hostname -I | awk '{print $1}')"
echo "Web account is configured in $CONFIG_DIR/config.yaml"
echo "Service enable requested: $ENABLE_SERVICES"
echo "Service start requested: $START_SERVICES"
echo "K2B USB0 overlay selection: $INSTALL_K2B_USB0_OVERLAY"
if [[ "$K2B_OVERLAY_SELECTED" == "1" \
  && -r /sys/firmware/devicetree/base/soc/usb@5101000/status \
  && "$(tr -d '\0' </sys/firmware/devicetree/base/soc/usb@5101000/status)" != "disabled" ]]; then
  echo "Reboot required before the K2B USB-C port enumerates as a gadget."
fi
