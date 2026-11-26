"""Reversible transition from the old RV terminal; never delete original reports or firmware."""
from __future__ import annotations
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from gadget_msc_printer.config import load_config, save_config
from gadget_msc_printer.intake.config import ConfigStore, defaults

STATE = Path('/var/lib/gadget-msc-printer')
LEGACY = Path('/var/lib/rv1126b-terminal')
BACKUPS = STATE/'install-backups'
OLD = ('rv1126b-usb-gadget', 'rv1126b-camera-preflight', 'rv1126b-camera-structured',
       'rv1126b-camera-pipeline', 'rv1126b-camera-preview', 'rv1126b-camera-media',
       'rv1126b-camera-web', 'rv1126b-terminal', 'rv1126b-terminal-display', 'rv1126b-enter-button')
NEW = ('gadget-mode', 'gadget-collector', 'gadget-web', 'jvlei-updater',
       'rv1126b-gateway-preflight', 'rv1126b-gateway-structured', 'rv1126b-gateway-camera',
       'rv1126b-gateway-media', 'rv1126b-gateway-preview', 'rv1126b-gateway-enter', 'rv1126b-gateway-screen')


def run(*arguments):
    subprocess.run(arguments, check=True, timeout=210, stdout=subprocess.DEVNULL)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
    path.chmod(0o600)


def database_copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sqlite3.connect(source) as original, sqlite3.connect(target) as backup:
        original.backup(backup)
    target.chmod(0o600)


def prepare():
    backup = BACKUPS/('terminal-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    backup.mkdir(parents=True, mode=0o700)
    services = {}
    for name in OLD:
        services[name] = {state: subprocess.run(['systemctl', 'is-'+state, name], capture_output=True, text=True).stdout.strip()
                          for state in ('active', 'enabled')}
    for name in ('config.json', 'management.yaml', 'entry-template.json', 'device/ReportInfo.xml'):
        source = LEGACY/name
        if source.is_file():
            target = backup/'legacy-config'/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            target.chmod(0o600)
    for name in ('report-upload.sqlite3', 'reports/reports.sqlite3', 'entries.sqlite3'):
        if (LEGACY/name).is_file(): database_copy(LEGACY/name, backup/'legacy-state'/name)
    for source in (Path('/boot/bootEnv.txt'), Path('/sys/firmware/fdt')):
        if source.is_file(): shutil.copyfile(source, backup/source.name)
    manifest = dict(old_services=services, old_application=str(Path('/opt/rv1126b-terminal').resolve()),
                    phase='prepared', kernel_unchanged=True, original_reports_preserved=True)
    cursor = Path('/sys/class/graphics/fbcon/cursor_blink')
    if cursor.is_file(): manifest['console_cursor_blink'] = cursor.read_text().strip()
    write(backup/'migration.json', manifest)
    print(json.dumps(dict(backup=str(backup), phase='prepared')))


def read_backup(path):
    path = Path(path).resolve()
    if not path.is_relative_to(BACKUPS.resolve()) or not path.name.startswith('terminal-'):
        raise RuntimeError('Unexpected migration backup path')
    return path, json.loads((path/'migration.json').read_text())


def stop_old():
    status = Path('/run/rv1126b-terminal/status.json')
    if status.is_file() and json.loads(status.read_text()).get('phase') in ('inputting', 'receiving_report', 'switching'):
        raise RuntimeError('Old terminal is busy; wait for the current task to finish')
    run('systemctl', 'stop', *[name+'.service' for name in reversed(OLD)])


def migrate(path):
    backup, manifest = read_backup(path)
    if manifest['phase'] != 'prepared': raise RuntimeError('This migration has already copied state')
    stop_old()
    old = load_config(LEGACY/'management.yaml')
    new = load_config('/etc/gadget-msc-printer/config.yaml')
    new.gadget.mode = json.loads((LEGACY/'config.json').read_text()).get('mode', 'msc_hid')
    new.gadget.udc_device = new.msc.udc_device = '21500000.usb'
    for key in ('username', 'password', 'session_hours'): setattr(new.web, key, getattr(old.web, key))
    for key in ('device_code', 'exam_doct', 'exam_doct_code'): setattr(new.device, key, getattr(old.device, key))
    for key in ('enabled', 'deduplicate', 'endpoint', 'hospital_code', 'timeout_seconds', 'retry_interval_seconds', 'max_attempts'):
        setattr(new.upload, key, getattr(old.upload, key))
    manifest['upload_was_enabled'] = new.upload.enabled
    new.upload.enabled = False  # Enable through the authenticated API only after service health checks.
    new.upload.user_agent = 'RV1126B-Report-Gateway'
    for key in ('deduplicate', 'auto_delete', 'restore_protected_files', 'protected_files', 'image_size_mb', 'label', 'stable_seconds', 'quiet_seconds'):
        setattr(new.msc, key, getattr(old.msc, key))
    new.cleanup = old.cleanup
    new.hotspot = old.hotspot
    new.company_update = old.company_update
    pdf_output = new.pdf.output_dir
    new.pdf = old.pdf
    new.pdf.output_dir = pdf_output
    physical_state = new.physical_printer.state_db
    new.physical_printer = old.physical_printer
    new.physical_printer.state_db = physical_state
    printer_output = new.printer.output_dir
    new.printer = old.printer
    new.printer.output_dir = printer_output
    image = Path(new.msc.image_path)
    if image.exists(): raise RuntimeError('New MSC image already exists; original state was not overwritten')
    image.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(old.msc.image_path, image)
    image.chmod(0o600)
    new_state = Path(new.msc.state_dir)
    new_state.mkdir(parents=True, exist_ok=True, mode=0o700)
    records = Path(old.msc.state_dir)/'files.jsonl'
    if records.exists(): shutil.copy2(records, new_state/'files.jsonl')
    (new_state/'last_mtime').write_text(str(image.stat().st_mtime_ns))
    mapping = {}
    with sqlite3.connect(LEGACY/'reports/reports.sqlite3') as connection:
        rows = connection.execute("SELECT pdf FROM reports WHERE status='completed' AND source IN ('msc','print')").fetchall()
    original_pdf_root = (LEGACY/'reports/pdf').resolve()
    pdf_root = Path(new.pdf.output_dir)
    pdf_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for (name,) in rows:
        source = Path(name).resolve()
        if not source.is_relative_to(original_pdf_root) or not source.is_file(): raise RuntimeError('Original report is missing or outside its directory')
        destination = pdf_root/source.name
        if destination.exists() and destination.read_bytes() != source.read_bytes(): raise RuntimeError('Report destination contains another file')
        shutil.copyfile(source, destination)
        destination.chmod(0o600)
        mapping[str(source)] = str(destination)
    queue = Path(new.upload.state_db)
    if queue.exists(): raise RuntimeError('New upload queue already exists; it was not overwritten')
    database_copy(LEGACY/'report-upload.sqlite3', queue)
    with sqlite3.connect(queue) as connection:
        for original, destination in mapping.items():
            connection.execute('UPDATE report_jobs SET pdf_path=?,pdf_name=? WHERE pdf_path=?', (destination, Path(destination).name, original))
        unmatched = connection.execute('SELECT pdf_path FROM report_jobs').fetchall()
        if any(not Path(item[0]).is_relative_to(pdf_root) for item in unmatched): raise RuntimeError('An upload job could not be mapped to its retained PDF')
    if Path(old.device.report_info_path).is_file():
        target = Path(new.device.report_info_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old.device.report_info_path, target)
        target.chmod(0o600)
    recognition = ConfigStore('/etc/gadget-msc-printer/recognition.json')
    config = recognition.load()
    rule_path = Path('/var/lib/rv1126b-camera/active-field-rules.json')
    camera_path = Path('/var/lib/rv1126b-camera/camera-settings.json')
    if rule_path.is_file() and camera_path.is_file():
        fields = json.loads(rule_path.read_text())['fields']
        for field in fields:
            if field.get('max_distance', 0) > 1: field['max_distance'] /= 1000
        settings = json.loads(camera_path.read_text())
        profile = dict(id='current_form', name='现有申请单', ocr_rotation=settings.get('ocr_rotation', 90),
                       document_long_side=settings.get('document_long_side', 3200),
                       region=dict(left=settings.get('recognition_left', 0), top=settings.get('recognition_top', .13),
                                   right=settings.get('recognition_right', 1), bottom=settings.get('recognition_bottom', .60)),
                       fields=fields, derived_fields=[], actions=[])
        config['profiles'] = [profile, defaults()['profiles'][0]]
        config['active_profile'] = profile['id']
        config['preview_rotation'] = settings.get('display_rotation', 90)
    config['display_rotation'] = 270
    recognition.save(config)
    save_config('/etc/gadget-msc-printer/config.yaml', new)
    manifest.update(phase='state_migrated', reports_copied=len(mapping), history_policy='h618_directory_scan')
    write(backup/'migration.json', manifest)
    print(json.dumps(dict(backup=str(backup), phase=manifest['phase'], reports_copied=len(mapping), debug_reports_excluded=True)))


def remove_new_gadget(path):
    root = Path('/sys/kernel/config/usb_gadget')
    path = root/path
    if path.name not in ('gmp_msc', 'gmp_printer') or path.parent != root: raise RuntimeError('Unexpected gadget path')
    if not path.exists(): return
    (path/'UDC').write_text('\n')
    for child in (path/'configs').rglob('*'):
        if child.is_symlink(): child.unlink()
    for child in (path/'functions').iterdir(): child.rmdir()
    for group in (path/'configs', path/'strings'):
        for child in sorted(group.rglob('*'), key=lambda item: len(item.parts), reverse=True):
            if child.is_dir(): child.rmdir()
        group.rmdir()
    (path/'functions').rmdir()
    path.rmdir()


def rollback(path):
    backup, manifest = read_backup(path)
    status = Path('/run/rv1126b-gateway/status.json')
    if status.is_file() and json.loads(status.read_text()).get('phase') == 'entering':
        raise RuntimeError('Wait for filling to complete before rollback')
    subprocess.run(['systemctl', 'stop', *[name+'.service' for name in reversed(NEW)]], check=False, timeout=210,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(['systemctl', 'disable', *[name+'.service' for name in NEW]], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for name in ('gmp_msc', 'gmp_printer'): remove_new_gadget(name)
    for name, states in manifest['old_services'].items():
        if states['enabled'] == 'enabled': run('systemctl', 'enable', name+'.service')
        if states['active'] == 'active': run('systemctl', 'start', name+'.service')
    if 'console_cursor_blink' in manifest:
        try: Path('/sys/class/graphics/fbcon/cursor_blink').write_text(manifest['console_cursor_blink'])
        except OSError: pass
    manifest['phase'] = 'rolled_back'
    write(backup/'migration.json', manifest)
    print(json.dumps(dict(phase='rolled_back', backup=str(backup), new_reports_retained=True)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'migrate', 'rollback'))
    parser.add_argument('--backup', type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0: raise RuntimeError('root required')
    if args.action == 'prepare': prepare()
    elif args.backup is None: parser.error('--backup is required')
    elif args.action == 'migrate': migrate(args.backup)
    else: rollback(args.backup)


if __name__ == '__main__': main()
