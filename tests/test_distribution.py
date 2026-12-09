import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('distribution', ROOT / 'tools/distribution.py')
d = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(d)
LICENSE = (ROOT / 'licenses/UE4SS-MIT.txt').read_bytes().replace(b'\r\n', b'\n')

def archive(entries=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as zipped:
        for name, data in (entries or {'dwmapi.dll': b'proxy', 'ue4ss/UE4SS.dll': b'loader', 'ue4ss/LICENSE': LICENSE}).items():
            entry = zipfile.ZipInfo()
            entry.filename = name
            zipped.writestr(entry, data)
    return stream.getvalue()

def selection(data):
    return {'asset': 'UE4SS_v3.0.1-1164-g5e627997.zip', 'version': 'v3.0.1-1164-g5e627997',
            'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
            'url': 'https://example.invalid/asset.zip', 'sourceCommit': '5e627997' + '0' * 32,
            'licenseSha256': hashlib.sha256(LICENSE).hexdigest(), 'gameBuild': '25553694',
            'releaseNotes': 'Unmodified UE4SS basic build v3.0.1-1164-g5e627997 for the cabin game.'}

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.data = archive()
        self.manifest = selection(self.data)

    def test_original_archive_and_license(self):
        self.assertEqual(d.validate(self.data, self.manifest, self.manifest['licenseSha256']), self.manifest['sha256'])

    def test_reject_modified_bytes(self):
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            d.validate(self.data + b'x', self.manifest)

    def test_reject_wrong_size(self):
        self.manifest['bytes'] += 1
        with self.assertRaisesRegex(ValueError, 'size mismatch'):
            d.validate(self.data, self.manifest)

    def test_reject_missing_loader(self):
        data = archive({'dwmapi.dll': b'proxy', 'ue4ss/LICENSE': LICENSE})
        with self.assertRaisesRegex(ValueError, 'missing original loader files'):
            d.validate(data, selection(data))

    def test_reject_unsafe_paths(self):
        for path in ('../outside.dll', '/absolute.dll', 'C:/outside.dll', 'ue4ss\\outside.dll'):
            with self.subTest(path=path):
                data = archive({'dwmapi.dll': b'proxy', 'ue4ss/UE4SS.dll': b'loader', 'ue4ss/LICENSE': LICENSE, path: b'x'})
                with self.assertRaisesRegex(ValueError, 'unsafe archive path'):
                    d.validate(data, selection(data))

    def test_reject_case_collision(self):
        data = archive({'dwmapi.dll': b'one', 'DWMAPI.dll': b'two', 'ue4ss/UE4SS.dll': b'loader', 'ue4ss/LICENSE': LICENSE})
        with self.assertRaisesRegex(ValueError, 'duplicate archive paths'):
            d.validate(data, selection(data))

    def test_reject_symlinks(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as zipped:
            entry = zipfile.ZipInfo('dwmapi.dll')
            entry.create_system = 3
            entry.external_attr = 0o120777 << 16
            zipped.writestr(entry, 'elsewhere.dll')
        data = stream.getvalue()
        with self.assertRaisesRegex(ValueError, 'symlink archive entry'):
            d.validate(data, selection(data))

    def test_reject_changed_license(self):
        data = archive({'dwmapi.dll': b'proxy', 'ue4ss/UE4SS.dll': b'loader', 'ue4ss/LICENSE': b'different'})
        with self.assertRaisesRegex(ValueError, 'license differs'):
            d.validate(data, selection(data), self.manifest['licenseSha256'])

    def test_preserve_bytes_and_receipt(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            source = Path(folder) / 'original.zip'
            source.write_bytes(self.data)
            target = Path(folder) / 'dist'
            result = d.prepare(self.manifest, source, target)
            self.assertEqual((target / self.manifest['asset']).read_bytes(), self.data)
            self.assertEqual(json.loads((target / self.manifest['asset']).with_suffix('.json').read_text()), result)
            self.assertTrue(result['unmodifiedUpstreamArchive'])

    def test_reject_asset_version_mismatch(self):
        self.manifest['version'] = 'v3.0.1-1165-g12345678'
        with self.assertRaisesRegex(ValueError, 'name/version mismatch'):
            d.prepare(self.manifest)

    def test_reject_short_source_commit(self):
        self.manifest['sourceCommit'] = '5e627997'
        with self.assertRaisesRegex(ValueError, 'full upstream commit'):
            d.prepare(self.manifest)

class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.manifest = selection(archive())
        self.manifest['acceptance'] = {'sha256': self.manifest['sha256'], 'gameBuild': '25553694', 'evidence': 'game start and gameplay passed'}
        self.env = {'RELEASE_TAG': self.manifest['version']}

    def test_reject_wrong_tag(self):
        self.env['RELEASE_TAG'] = 'v3.0.1'
        with self.assertRaisesRegex(ValueError, 'release tag'):
            d.release_gate(self.manifest, self.env)

    def test_reject_absent_or_wrong_acceptance(self):
        for accepted in ('', '0' * 64):
            with self.subTest(accepted=accepted):
                self.manifest['acceptance']['sha256'] = accepted
                with self.assertRaisesRegex(ValueError, 'no in-game acceptance'):
                    d.release_gate(self.manifest, self.env)

    def test_missing_acceptance_blocks(self):
        del self.manifest['acceptance']
        with self.assertRaisesRegex(ValueError, 'no in-game acceptance'):
            d.release_gate(self.manifest, self.env)

    def test_changed_package_cannot_reuse_acceptance(self):
        self.manifest['sha256'] = '1' * 64
        with self.assertRaisesRegex(ValueError, 'no in-game acceptance'):
            d.release_gate(self.manifest, self.env)

    def test_acceptance_needs_matching_game_build(self):
        self.manifest['gameBuild'] = '99999999'
        with self.assertRaisesRegex(ValueError, 'game build'):
            d.release_gate(self.manifest, self.env)

    def test_acceptance_needs_evidence(self):
        self.manifest['acceptance']['evidence'] = '  '
        with self.assertRaisesRegex(ValueError, 'evidence is empty'):
            d.release_gate(self.manifest, self.env)

    def test_manual_default_skips_without_secret(self):
        self.env['NEXUS_FILE_GROUP_ID'] = '123'
        report = d.release_gate(self.manifest, self.env)
        self.assertFalse(report['nexus_ready'])
        self.assertIn('not requested', report['nexus_status'])

    def test_missing_first_upload_is_explicit_skip(self):
        self.env['PUBLISH_NEXUS'] = 'true'
        report = d.release_gate(self.manifest, self.env)
        self.assertFalse(report['nexus_ready'])
        self.assertIn('first loader upload', report['nexus_status'])

    def test_configured_target_requires_authentication(self):
        self.env.update(PUBLISH_NEXUS='true', NEXUS_FILE_GROUP_ID='123')
        with self.assertRaisesRegex(ValueError, 'NEXUSMODS_API_KEY is unavailable'):
            d.release_gate(self.manifest, self.env)

    def test_valid_target_can_upload(self):
        self.env.update(PUBLISH_NEXUS='true', NEXUS_FILE_GROUP_ID='123', NEXUS_MOD_ID='456', NEXUS_API_KEY='test-placeholder')
        report = d.release_gate(self.manifest, self.env)
        self.assertTrue(report['nexus_ready'])
        self.assertEqual(report['mod_id'], '456')

    def test_reject_invalid_flags_and_ids(self):
        for key, value in (('PUBLISH_NEXUS', 'yes'), ('NEXUS_FILE_GROUP_ID', 'shortUID'), ('NEXUS_MOD_ID', '0')):
            with self.subTest(key=key):
                env = {**self.env, key: value}
                with self.assertRaises(ValueError):
                    d.release_gate(self.manifest, env)

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.data = archive()
        self.manifest = selection(self.data)
        self.manifest['acceptance'] = {'sha256': self.manifest['sha256'], 'gameBuild': '25553694', 'evidence': 'passed'}
        self.asset = {'name': 'UE4SS_v4.0.0.zip', 'id': 7, 'created_at': '2026-11-12T01:50:15Z',
                      'digest': 'sha256:' + hashlib.sha256(self.data).hexdigest(), 'size': len(self.data),
                      'browser_download_url': 'https://example.invalid/v4.0.0/UE4SS_v4.0.0.zip'}
        self.release = {'tag_name': 'v4.0.0', 'html_url': 'https://example.invalid/releases/v4.0.0', 'assets': [self.asset]}
        self.manifest['sha256'] = '0' * 64

    def responses(self, data=None):
        return [json.dumps(self.release).encode(), json.dumps({'sha': 'f' * 40}).encode(), self.data if data is None else data]

    def test_newest_basic_excludes_dev_and_other_files(self):
        newer = {**self.asset, 'id': 8, 'created_at': '2026-11-13T00:00:00Z', 'name': 'UE4SS_v4.0.1.zip'}
        dev = {**newer, 'id': 9, 'name': 'zDEV-UE4SS_v4.0.1.zip'}
        self.assertEqual(d.latest_basic([self.asset, dev, newer]), newer)

    def test_missing_basic_asset_fails(self):
        with self.assertRaisesRegex(ValueError, 'no recognizable basic asset'):
            d.latest_basic([])

    def test_version_order(self):
        self.assertLess(d.version_key('v3.0.1-1164-g5e627997'), d.version_key('v4.0.0'))
        self.assertLess(d.version_key('v4.0.0'), d.version_key('v4.0.0-37-ge88ee20e'))
        with self.assertRaisesRegex(ValueError, 'unrecognized'):
            d.version_key('experimental-latest')

    def test_same_package_does_not_download_or_write(self):
        self.manifest['sha256'] = self.asset['digest'].removeprefix('sha256:')
        with patch.object(d, 'get', return_value=json.dumps(self.release).encode()) as get, patch.dict(os.environ, {}, clear=True):
            self.assertEqual(d.candidate(self.manifest)['status'], 'unchanged')
            self.assertEqual(get.call_count, 1)

    def test_older_stable_is_not_proposed(self):
        self.manifest['version'] = 'v4.0.0-37-ge88ee20e'
        with patch.object(d, 'get', return_value=json.dumps(self.release).encode()) as get, patch.dict(os.environ, {}, clear=True):
            self.assertEqual(d.candidate(self.manifest)['status'], 'unchanged')
            self.assertEqual(get.call_count, 1)

    def test_missing_digest_fails(self):
        self.asset['digest'] = None
        with patch.object(d, 'get', return_value=json.dumps(self.release).encode()):
            with self.assertRaisesRegex(ValueError, 'no usable SHA-256'):
                d.candidate(self.manifest)

    def test_proposal_drops_acceptance_and_keeps_selection(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(d, 'ROOT', Path(folder)), patch.dict(os.environ, {}, clear=True), patch.object(d, 'get', side_effect=self.responses()):
            report = d.candidate(self.manifest)
            self.assertNotIn('acceptance', report)
            self.assertEqual((report['version'], report['sourceCommit'], report['url']), ('v4.0.0', 'f' * 40, self.asset['browser_download_url']))
            self.assertIn('v4.0.0', report['releaseNotes'])
            self.assertEqual(report['licenseSha256'], hashlib.sha256(LICENSE).hexdigest())
            self.assertEqual((Path(folder) / 'dist/candidate/UE4SS_v4.0.0.zip').read_bytes(), self.data)
            self.assertIn('acceptance', (Path(folder) / 'dist/candidate/pull-request.md').read_text(encoding='utf-8'))
            self.assertFalse((Path(folder) / 'distribution.json').exists())

    def test_write_updates_distribution(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(d, 'ROOT', Path(folder)), patch.dict(os.environ, {}, clear=True), patch.object(d, 'get', side_effect=self.responses()):
            d.candidate(self.manifest, write=True)
            written = json.loads((Path(folder) / 'distribution.json').read_text(encoding='utf-8'))
            self.assertEqual(written['version'], 'v4.0.0')
            self.assertNotIn('acceptance', written)

    def test_modified_candidate_fails_before_artifact(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(d, 'ROOT', Path(folder)), patch.object(d, 'get', side_effect=self.responses(self.data + b'x')):
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                d.candidate(self.manifest)
            self.assertFalse((Path(folder) / 'dist').exists())

class PinnedDownloadTests(unittest.TestCase):
    def setUp(self):
        self.data = archive()
        self.manifest = selection(self.data)
        self.match = {'name': self.manifest['asset'], 'digest': 'sha256:' + self.manifest['sha256'],
                      'browser_download_url': 'https://example.invalid/experimental/asset.zip'}

    def fake_get(self, releases, status=404):
        def get(url, api=False):
            if url == self.manifest['url']:
                raise d.urllib.error.HTTPError(url, status, 'error', {}, None)
            if api:
                return json.dumps({'assets': releases.get(url.rsplit('/', 1)[1], [])}).encode()
            if url == self.match['browser_download_url']:
                return self.data
            raise AssertionError(f'unexpected download {url}')
        return get

    def test_pinned_url_is_used_directly(self):
        with patch.object(d, 'get', return_value=self.data) as get:
            self.assertEqual(d.fetch_pinned(self.manifest), self.data)
            get.assert_called_once_with(self.manifest['url'])

    def test_missing_url_falls_back_to_archive(self):
        wrong = {**self.match, 'digest': 'sha256:' + '0' * 64, 'browser_download_url': 'https://example.invalid/wrong.zip'}
        with patch.object(d, 'get', side_effect=self.fake_get({'experimental': [wrong, self.match]})):
            self.assertEqual(d.fetch_pinned(self.manifest), self.data)

    def test_missing_url_falls_back_to_rolling_release(self):
        with patch.object(d, 'get', side_effect=self.fake_get({'experimental-latest': [self.match]})):
            self.assertEqual(d.fetch_pinned(self.manifest), self.data)

    def test_pruned_asset_fails(self):
        with patch.object(d, 'get', side_effect=self.fake_get({})):
            with self.assertRaisesRegex(ValueError, 'no longer published upstream'):
                d.fetch_pinned(self.manifest)

    def test_other_http_errors_are_not_masked(self):
        with patch.object(d, 'get', side_effect=self.fake_get({'experimental': [self.match]}, status=500)):
            with self.assertRaises(d.urllib.error.HTTPError):
                d.fetch_pinned(self.manifest)

class NoticeTests(unittest.TestCase):
    def test_selected_url_is_not_on_the_rolling_release(self):
        manifest = json.loads((ROOT / 'distribution.json').read_text())
        self.assertNotIn('/download/experimental-latest/', manifest['url'])
        self.assertNotIn('/download/experimental-latest/', (ROOT / 'README.md').read_text(encoding='utf-8'))

    def test_selected_license_hash_and_source(self):
        manifest = json.loads((ROOT / 'distribution.json').read_text())
        self.assertEqual(hashlib.sha256(LICENSE).hexdigest(), manifest['licenseSha256'])
        if '-g' in manifest['version']:
            self.assertTrue(manifest['sourceCommit'].startswith(manifest['version'].split('-g')[-1]))
        self.assertRegex(manifest['sourceCommit'], '^[0-9a-f]{40}$')

    def test_public_readme_support_and_local_links(self):
        text = (ROOT / 'README.md').read_text(encoding='utf-8')
        required = '> 🛟 **Need help or found a bug?** Get support at [support.doodesch.de/ue4ss](https://support.doodesch.de/ue4ss).'
        self.assertIn(required, text.split('## Download')[0])
        for file in ('distribution.json', 'docs/publishing.md', 'LICENSE.md', 'CREDITS.md', 'licenses/UE4SS-MIT.txt'):
            self.assertTrue((ROOT / file).is_file(), file)
        for file in ROOT.rglob('*'):
            if file.is_file() and '.git' not in file.parts and 'dist' not in file.parts and file.suffix in {'.md', '.py', '.yml', '.json', '.txt'}:
                content = file.read_text(encoding='utf-8')
                self.assertNotIn(chr(0x2014), content, str(file))
                self.assertNotIn(chr(0x2013), content, str(file))

if __name__ == '__main__':
    unittest.main()
