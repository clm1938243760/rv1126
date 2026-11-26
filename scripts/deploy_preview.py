"""Package and deploy only the camera-preview update; preserve an on-board code backup."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile
from deploy_board import ROOT, OUT, connect, run


def package():
    names = ['src/gadget_msc_printer/web.py', 'src/gadget_msc_printer/intake/web.py',
             'scripts/install_video_preview.py', 'scripts/install_rv1126b.py',
             'camera/scripts/rv1126b_camera_stream_mpp.sh', 'camera/scripts/rv1126b_camera_mediamtx.yml',
             'camera/scripts/rv1126b_wait_main.py']
    files = [ROOT / name for name in names]
    files.extend(p for p in (ROOT / 'portal/portal/dist').rglob('*') if p.is_file())
    path = OUT / 'preview-update.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        for source in files: archive.add(source, arcname=source.relative_to(ROOT).as_posix(), recursive=False)
    metadata = {'file': str(path), 'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'file_count': len(files)}
    (OUT / 'preview-package.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    print(json.dumps(metadata), flush=True)
    return metadata


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--deploy', action='store_true')
    args = parser.parse_args()
    info = package()
    if args.deploy:
        client = connect()
        try:
            sftp = client.open_sftp()
            try: sftp.put(info['file'], '/tmp/rv1126b-preview-update.tar.gz')
            finally: sftp.close()
            source = '''import datetime,hashlib,tarfile,shutil
from pathlib import Path
root=Path('/opt/gadget-msc-printer').resolve()
assert root.is_relative_to('/opt') and root.is_dir()
payload=Path('/tmp/rv1126b-preview-update.tar.gz')
assert hashlib.sha256(payload.read_bytes()).hexdigest()==EXPECTED_SHA
backup=Path('/var/lib/gadget-msc-printer/install-backups')/('preview-code-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
backup.mkdir(mode=0o700)
with tarfile.open(payload) as archive:
 for entry in archive.getmembers():
  relative=Path(entry.name)
  assert not relative.is_absolute() and '..' not in relative.parts
  previous=root/relative
  if previous.is_file():
   target=backup/relative;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(previous,target)
 archive.extractall(root,filter='data')
print('PREVIEW_CODE_INSTALLED',backup)
'''.replace('EXPECTED_SHA', repr(info['sha256']))
            result = run(client, 'python3 -', source)
            assert result['exit_code'] == 0
            result = run(client, 'python3 /opt/gadget-msc-printer/scripts/install_video_preview.py --activate', timeout=40)
            (OUT / 'preview-install.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            assert result['exit_code'] == 0
        finally: client.close()
