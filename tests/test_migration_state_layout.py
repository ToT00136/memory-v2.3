"""Canonical service layout, CLI and real HTTP-handler chain over synthetic data."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from memory_core.migration import migrate, rollback, checked_path, main
from memory_service.security import digest
from tests.workspace_temp import directory_link
from tests.v23_helpers import request
import tests.test_v23_api as api
import tests.test_v23_migration as fixture


class MigrationStateLayoutTests(unittest.TestCase):
    setUp = fixture.MigrationTests.setUp
    migrate = fixture.MigrationTests.migrate

    def arguments(self):
        return {'account': fixture.ACCOUNT, 'chat': fixture.CHAT, 'scope': fixture.SCOPE,
                'subject_map': {fixture.SUBJECT: 'project:synthetic'}}

    def cli(self, arguments):
        stream = io.StringIO()
        with redirect_stdout(stream):
            main(arguments)
        return json.loads(stream.getvalue())

    def test_dry_run_derives_exact_service_path_without_creating_state(self):
        report = self.migrate()
        self.assertEqual(Path(report['destination']), self.state_dir / 'v2' / digest(fixture.SCOPE))
        self.assertEqual(Path(report['stateDir']), self.state_dir)
        self.assertEqual(report['layout'], 'memory-service-v2')
        self.assertFalse(self.state_dir.exists())

    def test_missing_state_dir_or_manual_destination_fails_before_source_read(self):
        with patch('memory_core.migration.sqlite3.connect', side_effect=AssertionError('must not read')):
            with self.assertRaisesRegex(ValueError, 'state_dir is required'):
                migrate(self.source, self.root / 'guessed-destination', **self.arguments())
            with self.assertRaisesRegex(ValueError, 'omit destination'):
                migrate(self.source, self.root / 'guessed-destination', state_dir=self.state_dir,
                        **self.arguments())

    def test_state_exemption_is_exact_target_not_sources_or_other_descendants(self):
        with patch('memory_core.migration.sqlite3.connect', side_effect=AssertionError('must not read')):
            with self.assertRaisesRegex(ValueError, 'outside state'):
                migrate(self.state_dir / 'legacy.sqlite3', state_dir=self.state_dir, **self.arguments())
        self.assertEqual(checked_path(self.destination, state_target=self.destination), self.destination)
        for path in (self.state_dir / 'legacy.sqlite3', self.state_dir / 'v2' / ('f'*64),
                     self.state_dir / 'v2' / digest(fixture.SCOPE) / 'other.sqlite3'):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    checked_path(path, state_target=self.destination)

    def test_state_target_exemption_does_not_allow_junctions_or_symlinks(self):
        self.state_dir.mkdir()
        elsewhere = self.root / 'synthetic-linked-target'
        elsewhere.mkdir()
        directory_link(self.state_dir / 'v2', elsewhere)
        with self.assertRaisesRegex(ValueError, 'linked migration paths'):
            self.migrate(apply=True)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_cli_migrate_then_memory_application_recall_then_rollback(self):
        before = self.source.read_bytes()
        manifest = self.root / 'migration.json'
        manifest.write_text(json.dumps({'source': str(self.source), **self.arguments()}), encoding='utf-8')
        report = self.cli(['--manifest', str(manifest), '--state-dir', str(self.state_dir), '--apply'])
        config = api.RegisteredConfiguration({'memory': {'enabled': True},
            'scopes': [{'scope': fixture.SCOPE}], 'credentials': [{'principalId': 'synthetic-host',
                'token': 'synthetic-layout-token', 'grants': [{'scope': fixture.SCOPE,
                    'subjectIds': ['project:synthetic'], 'capabilities': ['memory:read'], 'perspectives': ['self']}]}]})
        app = api.MemoryApplication(self.root, state_dir=self.state_dir, configuration=config)
        try:
            status, response = request(app, '/v2/recall', {'scope': fixture.SCOPE, 'query': '合成项目'},
                                       token='synthetic-layout-token')
            self.assertEqual(status, 200, response)
            self.assertGreater(len(response['data']['items']), 0)
            self.assertFalse(response['data']['abstain'])
            self.assertEqual(response['data']['items'][0]['memoryId'], self.saved['memoryIds'][0])
            rt = next(iter(app.v2.runtimes.values()))
            self.assertEqual(Path(rt.store.db_path), Path(report['destination']) / 'memory.sqlite3')
        finally:
            app.close()
        retired = self.cli(['--rollback', report['destination'], '--state-dir', str(self.state_dir), '--apply'])
        self.assertEqual(retired['status'], 'rolled-back')
        self.assertTrue(Path(retired['retired']).is_relative_to(self.state_dir / 'v2'))
        self.assertEqual(self.source.read_bytes(), before)

    def test_cli_rejects_old_destination_manifest_instead_of_guessing(self):
        manifest = self.root / 'old-migration.json'
        manifest.write_text(json.dumps({'source': str(self.source), 'destination': str(self.root / 'wrong'),
                                        **self.arguments()}), encoding='utf-8')
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(['--manifest', str(manifest)])
        self.assertEqual(error.exception.code, 2)
        self.assertFalse((self.root / 'wrong').exists())

    def test_rollback_rejects_wrong_state_dir_and_scope_before_database_open(self):
        report = self.migrate(apply=True)
        with self.assertRaisesRegex(ValueError, 'derived scope under state_dir'):
            rollback(self.destination, state_dir=self.root / 'other-state')
        report['scope'] = {**fixture.SCOPE, 'namespace': 'wrong-scope'}
        (self.destination / 'migration.json').write_text(json.dumps(report), encoding='utf-8')
        with patch('memory_core.migration.sqlite3.connect', side_effect=AssertionError('must not read')):
            with self.assertRaisesRegex(ValueError, 'scope does not match'):
                rollback(self.destination, state_dir=self.state_dir)
