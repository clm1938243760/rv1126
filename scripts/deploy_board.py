from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import struct
import time
import paramiko

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'output'


def connect(host='198.51.100.173'):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10)
    if os.name == 'nt':
        sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack('!I', int(os.environ.get('RV_INTERFACE_INDEX', '7'))))
        sock.bind((os.environ.get('RV_LOCAL_IP', '198.51.100.140'), 0))
    sock.connect((host, 22))
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, username='root', password=os.environ['RV1126_AUDIT_PASSWORD'], sock=sock,
                   timeout=10, auth_timeout=10, banner_timeout=10, allow_agent=False, look_for_keys=False)
    return client


def run(client, command, source=None, timeout=30):
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    if source is not None:
        stdin.write(source)
        stdin.flush()
        stdin.channel.shutdown_write()
    result = {'command': command, 'stdout': stdout.read().decode('utf-8', 'replace'),
              'stderr': stderr.read().decode('utf-8', 'replace'), 'exit_code': stdout.channel.recv_exit_status()}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def metadata(): return json.loads((OUT / 'board-deployment.json').read_text(encoding='utf-8'))
def save(value): (OUT / 'board-deployment.json').write_text(json.dumps(value, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['upload', 'install', 'status', 'core-tests', 'activate'])
    parser.add_argument('--host', default='198.51.100.173')
    args = parser.parse_args()
    client = connect(args.host)
    try:
        if args.action == 'upload':
            info = json.loads((OUT / 'deployment-package.json').read_text())
            package = Path(info['path'])
            assert hashlib.sha256(package.read_bytes()).hexdigest() == info['sha256']
            stamp = time.strftime('%Y%m%d-%H%M%S')
            remote = '/tmp/rv1126b-gateway-' + stamp + '.tar.gz'
            stage = '/tmp/rv1126b-gateway-release-' + stamp
            sftp = client.open_sftp()
            try: sftp.put(str(package), remote)
            finally: sftp.close()
            source = 'import hashlib,tarfile\nfrom pathlib import Path\n'
            source += f'p=Path({remote!r});assert hashlib.sha256(p.read_bytes()).hexdigest()=={info["sha256"]!r}\n'
            source += f't=Path({stage!r});t.mkdir(mode=0o700)\n'
            source += 'with tarfile.open(p) as a:a.extractall(t,filter="data")\nprint("EXTRACTED",t)\n'
            result = run(client, 'python3 -', source)
            assert result['exit_code'] == 0
            save({**info, 'remote_archive': remote, 'stage': stage, 'stamp': stamp})
        elif args.action == 'install':
            data = metadata()
            data['install_unit'] = 'rv1126b-gateway-install-' + data['stamp']
            save(data)
            result = run(client, 'systemd-run --no-block --unit=' + data['install_unit'] +
                         ' --property=Type=oneshot /usr/bin/python3 ' + shlex.quote(data['stage'] + '/scripts/install_rv1126b.py'))
            assert result['exit_code'] == 0
        elif args.action == 'status':
            data = metadata() if (OUT / 'board-deployment.json').exists() else {}
            units = ['rv1126b-gateway-dependencies-20261124.service']
            if data.get('install_unit'): units.append(data['install_unit'] + '.service')
            for unit in units:
                result = run(client, 'systemctl show ' + shlex.quote(unit) + ' -p ActiveState -p SubState -p ExecMainStatus; journalctl -u ' + shlex.quote(unit) + ' -n 8 --no-pager')
                (OUT / (unit + '.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        elif args.action == 'core-tests':
            data = metadata()
            stage = data['stage']
            result = run(client, shlex.quote(stage + '/camera/bin/rk3568_pipeline_core_tests') + ' && ' +
                         shlex.quote(stage + '/camera/bin/rv1126b_jpeg_encode_tests'), timeout=30)
            (OUT / 'board-native-tests.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
            assert result['exit_code'] == 0
        elif args.action == 'activate':
            result = run(client, 'systemctl disable --now capture.service && '
                         'systemctl enable cups.service gadget-mode.service gadget-collector.service gadget-web.service jvlei-updater.service && '
                         'systemctl restart cups.service gadget-mode.service gadget-collector.service gadget-web.service jvlei-updater.service', timeout=60)
            (OUT / 'board-activation.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
            assert result['exit_code'] == 0
    finally: client.close()


if __name__ == '__main__': main()
