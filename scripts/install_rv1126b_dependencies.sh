#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-yaml python3-pil python3-aiohttp \
 dosfstools util-linux ghostscript libgxps-utils openssl device-tree-compiler \
 network-manager dnsmasq-base iptables ipp-usb cups cups-client cups-filters \
 printer-driver-brlaser printer-driver-pxljr printer-driver-foo2zjs \
 openprinting-ppds foomatic-db-compressed-ppds fonts-droid-fallback fonts-wqy-microhei \
 libzxing3 libzbar0
