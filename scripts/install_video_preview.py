#!/usr/bin/env python3
"""Install the verified full-FOV 1080p MPP/WebRTC secondary camera path."""
import argparse
import datetime
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path('/opt/gadget-msc-printer')
UNITS = Path('/etc/systemd/system')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--activate', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0: raise RuntimeError('root required')
    media = shutil.which('mediamtx')
    if not media: raise RuntimeError('MediaMTX is missing')
    subprocess.run(['gst-inspect-1.0', 'mpph264enc'], stdout=subprocess.DEVNULL, check=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = Path('/var/lib/gadget-msc-printer/install-backups') / ('preview-' + stamp)
    backup.mkdir(parents=True, mode=0o700)
    common = f'''[Service]
Type=simple
User=root
Group=root
WorkingDirectory={ROOT}
Environment=PYTHONPATH={ROOT}/src
UMask=0077
Restart=on-failure
RestartSec=3
KillMode=control-group
'''
    specifications = {
        'media': ('After=network.target\n', media + ' ' + str(ROOT / 'camera/scripts/rv1126b_camera_mediamtx.yml'), ''),
        'preview': ('After=rv1126b-gateway-camera.service rv1126b-gateway-media.service\n'
                    'Requires=rv1126b-gateway-camera.service\nWants=rv1126b-gateway-media.service\n'
                    'PartOf=rv1126b-gateway-camera.service\n',
                    '/bin/bash ' + str(ROOT / 'camera/scripts/rv1126b_camera_stream_mpp.sh'),
                    'ExecStartPre=/usr/bin/python3 ' + str(ROOT / 'camera/scripts/rv1126b_wait_main.py') + '\n'),
    }
    for name, (dependencies, executable, extra) in specifications.items():
        path = UNITS / f'rv1126b-gateway-{name}.service'
        if path.exists(): shutil.copy2(path, backup / path.name)
        path.write_text('[Unit]\nDescription=RV1126B camera ' + name + '\nPartOf=gadget-web.service\n' + dependencies + '\n' + common + extra + 'ExecStart=' + executable + '\n[Install]\nWantedBy=multi-user.target\n')
    dropin = UNITS / 'gadget-web.service.d'
    dropin.mkdir(exist_ok=True)
    (dropin / 'video-preview.conf').write_text('[Unit]\nWants=rv1126b-gateway-media.service rv1126b-gateway-preview.service\n')
    camera = UNITS / 'rv1126b-gateway-camera.service.d'
    camera.mkdir(exist_ok=True)
    (camera / 'video-preview.conf').write_text('[Service]\nEnvironment=PREVIEW_INTERVAL_MS=1000\nExecStartPre=/usr/bin/rm -f /run/rv1126b-gateway/live-detection.json\n')
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    if args.activate:
        subprocess.run(['systemctl', 'restart', 'gadget-web.service'], check=True)
    print('Installed 1080p full-FOV camera preview; backup:', backup)


if __name__ == '__main__': main()
