import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

from jvlei_update.updater import ApplicationInstaller, StateStore, UpdaterConfig, UpdaterError


class ConfigurationRollbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = UpdaterConfig(config_dir=str(self.root/'config'), state_dir=str(self.root/'state'),
                                    product='rv1126b-report-gateway')
        self.installer = ApplicationInstaller(self.config, StateStore(self.root/'state.json'))
        self.installer.RV_UNIT_DIR = self.root/'units'
        self.installer.RV_UNIT_DIR.mkdir()
        (self.root/'config').mkdir()

    def tearDown(self): self.tmp.cleanup()

    def test_restore_recognition_and_upload_configuration_without_touching_reports(self):
        recognition = self.root/'config/recognition.json'
        recognition.write_text('{"version":1,"display_rotation":180}')
        (self.root/'config/config.yaml').write_text('upload:\n  enabled: true\n')
        report = self.root/'reports/report.pdf'
        report.parent.mkdir()
        report.write_bytes(b'unchanged-report')
        backup = self.installer._backup_configuration('0.82.1')
        recognition.write_text('{"version":2,"display_rotation":270}')
        self.installer._restore_configuration(backup)
        self.assertIn('"version":1', recognition.read_text())
        self.assertEqual(report.read_bytes(), b'unchanged-report')

    def test_validate_the_entire_archive_before_writing_any_configuration(self):
        target = self.root/'config/recognition.json'
        target.write_bytes(b'current')
        archive_path = self.root/'invalid.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as archive:
            for name in ('config/recognition.json', 'config/../../outside'):
                member = tarfile.TarInfo(name)
                member.size = 3
                archive.addfile(member, io.BytesIO(b'old'))
        with self.assertRaises(UpdaterError): self.installer._restore_configuration(archive_path)
        self.assertEqual(target.read_bytes(), b'current')

    def test_link_entries_are_rejected(self):
        archive_path = self.root/'link.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as archive:
            member = tarfile.TarInfo('config/link')
            member.type = tarfile.SYMTYPE
            member.linkname = '/outside'
            archive.addfile(member)
        with self.assertRaises(UpdaterError): self.installer._restore_configuration(archive_path)

    def test_service_backup_restores_old_units_and_removes_only_new_known_units(self):
        old_unit = self.installer.RV_UNIT_DIR/'gadget-web.service'
        old_unit.write_text('[Service]\nExecStart=old\n')
        backup = self.installer._backup_rv_units('test')
        old_unit.write_text('[Service]\nExecStart=new\n')
        new_unit = self.installer.RV_UNIT_DIR/'rv1126b-gateway-preview.service'
        new_unit.write_text('new-preview')
        unrelated = self.installer.RV_UNIT_DIR/'unrelated.service'
        unrelated.write_text('preserved')
        self.installer._restore_rv_units(backup)
        self.assertIn('ExecStart=old', old_unit.read_text())
        self.assertFalse(new_unit.exists())
        self.assertEqual(unrelated.read_text(), 'preserved')

    def prepare_rollback(self):
        current = self.root/'application'
        previous = self.root/'previous'
        for path, version in ((current, '0.82.1'), (previous, '0.82.0')):
            path.mkdir()
            (path/'VERSION').write_text(version)
        self.config.application_path = str(current)
        recognition = self.root/'config/recognition.json'
        recognition.write_text('{"version":1,"display_rotation":180}')
        backup = self.installer._backup_configuration('0.82.1')
        recognition.write_text('{"version":2,"display_rotation":270}')
        self.installer.state_store.write({'previous_release': str(previous), 'current_version': '0.82.1', 'configuration_backup': str(backup)})
        return recognition

    def test_manual_rollback_restores_matching_configuration_and_retains_reverse_backup(self):
        recognition = self.prepare_rollback()
        def health(version):
            self.assertEqual(version, '0.82.0')
            self.assertIn('"version":1', recognition.read_text())
        with mock.patch.object(self.installer, '_stop_services'), mock.patch.object(self.installer, '_atomic_symlink'), \
             mock.patch.object(self.installer, '_start_services'), mock.patch.object(self.installer, '_health_check', side_effect=health):
            result = self.installer.rollback()
        self.assertEqual(result['version'], '0.82.0')
        reverse = Path(self.installer.state_store.read()['configuration_backup'])
        self.installer._restore_configuration(reverse)
        self.assertIn('"version":2', recognition.read_text())

    def test_failed_rollback_recovers_the_current_configuration(self):
        recognition = self.prepare_rollback()
        with mock.patch.object(self.installer, '_stop_services'), mock.patch.object(self.installer, '_atomic_symlink'), \
             mock.patch.object(self.installer, '_start_services'), mock.patch.object(self.installer, '_restart_services_after_failure'), \
             mock.patch.object(self.installer, '_health_check', side_effect=UpdaterError('test unhealthy')):
            with self.assertRaises(UpdaterError): self.installer.rollback()
        self.assertIn('"version":2', recognition.read_text())
        self.assertEqual(self.installer.state_store.read()['current_version'], '0.82.1')


if __name__ == '__main__': unittest.main()
