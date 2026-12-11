#!/usr/bin/env python3
"""Install the merged RV1126B application with saved configuration and vendor-service state."""
from __future__ import annotations
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
DEST = Path('/opt/gadget-msc-printer')
STATE = Path('/var/lib/gadget-msc-printer')
RUN = '/run/rv1126b-gateway'
UNITS = Path('/etc/systemd/system')


def command(*args): subprocess.run(args, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--activate', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0: raise RuntimeError('root required')
    compatible = Path('/proc/device-tree/compatible').read_bytes()
    if b'rockchip,rv1126b\0' not in compatible: raise RuntimeError('RV1126B board required')
    for name in ('bin/rk3568_native_pipeline_service', 'models/manifest.json'):
        if not (SOURCE / 'camera' / name).is_file(): raise RuntimeError('Missing camera artifact: ' + name)
    if not (SOURCE / 'portal/portal/dist/index.html').is_file(): raise RuntimeError('Build the portal before installing')
    for artifact in (SOURCE / 'camera/bin').iterdir():
        if artifact.is_file(): artifact.chmod(0o755)
    manifest = json.loads((SOURCE / 'camera/models/manifest.json').read_text())
    import hashlib
    if manifest['target_platform'] != 'rv1126b': raise RuntimeError('Wrong model target')
    for item in manifest['models']:
        if hashlib.sha256((SOURCE / 'camera/models' / item['output']).read_bytes()).hexdigest() != item['sha256']:
            raise RuntimeError('Model checksum mismatch')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = STATE / 'install-backups' / stamp
    backup.mkdir(parents=True, mode=0o700)
    config_dir = Path('/etc/gadget-msc-printer')
    existed = (config_dir / 'config.yaml').exists()
    if config_dir.exists(): shutil.copytree(config_dir, backup / 'config')
    services = ['capture.service', 'gadget-mode.service', 'gadget-collector.service', 'gadget-web.service',
                'jvlei-updater.service', 'rv1126b-gateway-preflight.service', 'rv1126b-gateway-structured.service',
                'rv1126b-gateway-camera.service', 'rv1126b-gateway-enter.service', 'rv1126b-gateway-screen.service']
    states = {}
    for service in services:
        states[service] = {key: subprocess.run(['systemctl', 'is-' + key, service], capture_output=True, text=True).stdout.strip()
                           for key in ('active', 'enabled')}
        if (UNITS / service).exists(): shutil.copy2(UNITS / service, backup / service)
    (backup / 'services.json').write_text(json.dumps(states, indent=2))
    if DEST.exists():
        # Keep the prior code independently for rollback; do not copy report data or venv caches.
        shutil.copytree(DEST.resolve(), backup / 'application', ignore=shutil.ignore_patterns('.venv', 'node_modules', '__pycache__'))
    env = dict(os.environ, ENABLE_SERVICES='0', START_SERVICES='0', INSTALL_K2B_USB0_OVERLAY='0', INSTALL_PACKAGES='0')
    subprocess.run(['bash', str(SOURCE / 'scripts/install.sh')], env=env, check=True)
    sys.path.insert(0, str(DEST / 'src'))
    from gadget_msc_printer.config import load_config, save_config
    from gadget_msc_printer.intake.config import ConfigStore
    config = load_config(config_dir / 'config.yaml')
    if not existed:
        config.gadget.mode = 'msc_hid'
        config.gadget.udc_device = config.msc.udc_device = '21500000.usb'
        config.msc.image_size_mb = 64
        config.upload.enabled = False
        config.upload.user_agent = 'RV1126B-Report-Gateway'
        save_config(config_dir / 'config.yaml', config)
    recognition = ConfigStore(config_dir / 'recognition.json')
    if not recognition.path.exists(): recognition.save(recognition.load())
    # All services share the original application's versioned root, so upgrades/rollback switch them together.
    common = f'''User=root
Group=root
WorkingDirectory={DEST}
Environment=PYTHONPATH={DEST}/src:{DEST}/camera/report_parser/src
Environment=PYTHONUNBUFFERED=1
UMask=0077
RuntimeDirectory=rv1126b-gateway
RuntimeDirectoryMode=0700
RuntimeDirectoryPreserve=yes
Restart=on-failure
RestartSec=3
LimitCORE=0
TimeoutStopSec=180
ExecStartPre=/usr/bin/python3 -m gadget_msc_printer.intake.wait_ready
'''
    commands = {
        'structured': (f'/usr/bin/python3 {DEST}/camera/scripts/native_structured_worker.py --socket {RUN}/structured.sock --input {RUN}/native-ocr.json --schema {RUN}/active-field-rules.json --full-text-output {RUN}/full-text.json --structured-output {RUN}/structured-result.json --status-output {RUN}/structured-status.json', '', ''),
        'camera': (f'{DEST}/camera/bin/rk3568_native_pipeline_service {DEST}/camera/models/docaligner-rv1126b-fp16.rknn {DEST}/camera/models/det-rv1126b-fp16.rknn {DEST}/camera/models/rec-rv1126b-fp16.rknn /dev/rv1126b-camera-main {RUN}/native-status.json {RUN}/native-ocr.json {RUN}/structured.sock',
                   'After=rv1126b-gateway-preflight.service rv1126b-gateway-structured.service\nRequires=rv1126b-gateway-preflight.service rv1126b-gateway-structured.service\n',
                   f'Environment=CAMERA_ENV_FILE={RUN}/camera.env\nEnvironment=FIELD_RULES_FILE={RUN}/active-field-rules.json\nEnvironment=FULL_PREVIEW_FILE={RUN}/preview.jpg\nEnvironment=LIVE_DETECTION_FILE={RUN}/live-detection.json\nEnvironment=PREVIEW_JPEG_QUALITY=75\nEnvironment=PREVIEW_INTERVAL_MS=500\nEnvironment=OCR_PRESERVE_ASPECT=1\nEnvironment=NPU_MIN_FREQUENCY_HZ=0\nEnvironment=PAPER_DETECTOR_ROTATION=90\n'),
        'enter': ('/usr/bin/python3 -m gadget_msc_printer.intake.enter_button', '', ''),
        'screen': ('/usr/bin/python3 -m gadget_msc_printer.intake.screen', '', ''),
    }
    for name, (executable, dependencies, extra) in commands.items():
        text = f'[Unit]\nDescription=RV1126B gateway {name}\nAfter=gadget-web.service\nPartOf=gadget-web.service\n{dependencies}\n[Service]\n{common}{extra}ExecStart={executable}\n\n[Install]\nWantedBy=multi-user.target\n'
        (UNITS / f'rv1126b-gateway-{name}.service').write_text(text)
    (UNITS / 'rv1126b-gateway-preflight.service').write_text(f'''[Unit]
Description=RV1126B connected-camera discovery
After=rkaiq_3A.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 {DEST}/camera/scripts/rv1126b_camera_preflight.py
[Install]
WantedBy=multi-user.target
''')
    dropin = UNITS / 'gadget-web.service.d'
    dropin.mkdir(exist_ok=True)
    (dropin / 'rv1126b.conf').write_text('[Unit]\nWants=' + ' '.join(f'rv1126b-gateway-{name}.service' for name in commands) + '\n[Service]\nUMask=0077\nTimeoutStopSec=180\n')
    command('systemctl', 'daemon-reload')
    command(sys.executable, str(DEST / 'scripts/install_video_preview.py'))
    if args.activate:
        command('systemctl', 'disable', '--now', 'capture.service')
        subprocess.run(['systemctl', 'disable', '--now', 'getty@tty1.service'], check=False)
        units = ['cups.service', 'gadget-mode.service', 'gadget-collector.service', 'gadget-web.service', 'jvlei-updater.service']
        command('systemctl', 'enable', *units)
        command('systemctl', 'restart', *units)
    print(json.dumps({'installed': str(DEST), 'backup': str(backup), 'activated': args.activate}))


if __name__ == '__main__': main()
