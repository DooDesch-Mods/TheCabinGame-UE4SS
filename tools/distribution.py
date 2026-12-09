"""Check original UE4SS assets and prepare version-pinned distribution packages."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = 'https://api.github.com/repos/UE4SS-RE/RE-UE4SS'
# experimental-latest is a rolling release: each upstream build replaces its assets.
# The experimental release keeps older builds, so pinned URLs point there.
LATEST_TAG = 'experimental-latest'
ARCHIVE_TAG = 'experimental'
# Update proposals follow stable upstream releases only; each one needs an in-game test before it ships.
STABLE_URL = f'{UPSTREAM}/releases/latest'
ASSET_PATTERN = re.compile(r'^UE4SS_(v\d+\.\d+\.\d+(?:-\d+-g[0-9a-f]+)?)\.zip$')
VERSION_PATTERN = re.compile(r'v(\d+)\.(\d+)\.(\d+)(?:-(\d+)-g[0-9a-f]+)?')
REQUIRED = {'dwmapi.dll', 'ue4ss/UE4SS.dll', 'ue4ss/LICENSE'}

def get(url, api=False):
    headers = {'User-Agent': 'DooDesch-UE4SS-Distribution', 'Accept': 'application/vnd.github+json' if api else '*/*'}
    if api and (token := os.environ.get('GH_TOKEN')):
        headers['Authorization'] = 'Bearer ' + token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
        if response.status != 200:
            raise ValueError(f'download {url}: HTTP {response.status}')
        return response.read()

def release_assets(tag):
    return json.loads(get(f'{UPSTREAM}/releases/tags/{tag}', api=True))['assets']

def find_asset(tag, name, digest):
    for asset in release_assets(tag):
        if asset['name'] == name and asset.get('digest') == digest:
            return asset
    return None

def fetch_pinned(manifest):
    try:
        return get(manifest['url'])
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        print(f'warn: pinned URL returned 404, looking up {manifest["asset"]} in upstream releases: {manifest["url"]}', file=sys.stderr)
    for tag in (ARCHIVE_TAG, LATEST_TAG):
        asset = find_asset(tag, manifest['asset'], 'sha256:' + manifest['sha256'])
        if asset:
            print(f'warn: pinned asset found in upstream release {tag}, update distribution.json url to {asset["browser_download_url"]}', file=sys.stderr)
            return get(asset['browser_download_url'])
        print(f'info: upstream release {tag} has no asset {manifest["asset"]} with the pinned SHA-256', file=sys.stderr)
    raise ValueError(f'pinned asset {manifest["asset"]} is no longer published upstream; select a new candidate')

def validate(data, manifest, license_hash=None):
    digest = hashlib.sha256(data).hexdigest()
    if digest != manifest['sha256']:
        raise ValueError(f'asset SHA-256 mismatch: expected={manifest["sha256"]}, actual={digest}')
    if len(data) != manifest['bytes']:
        raise ValueError(f'asset size mismatch: expected={manifest["bytes"]}, actual={len(data)}')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(set(name.casefold() for name in names)):
            raise ValueError('duplicate archive paths')
        for entry in archive.infolist():
            name = entry.orig_filename
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name or '\x00' in name:
                raise ValueError(f'unsafe archive path: {name}')
            if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f'symlink archive entry: {name}')
        if not REQUIRED.issubset(names):
            raise ValueError(f'missing original loader files: {sorted(REQUIRED - set(names))}')
        corrupt = archive.testzip()
        if corrupt:
            raise ValueError(f'corrupt archive member: {corrupt}')
        license_data = archive.read('ue4ss/LICENSE').replace(b'\r\n', b'\n')
        if license_hash and hashlib.sha256(license_data).hexdigest() != license_hash:
            raise ValueError('archive license differs from the pinned upstream MIT license')
    return digest

def output(values):
    if path := os.environ.get('GITHUB_OUTPUT'):
        with Path(path).open('a', encoding='utf-8') as stream:
            for name, value in values.items():
                text = str(value).lower() if isinstance(value, bool) else str(value)
                if '\n' in text or '\r' in text:
                    raise ValueError(f'multiline value is not supported for output {name}')
                stream.write(f'{name}={text}\n')

def prepare(manifest, source=None, target=None):
    if manifest['asset'] != f'UE4SS_{manifest["version"]}.zip' or not ASSET_PATTERN.fullmatch(manifest['asset']):
        raise ValueError('manifest asset name/version mismatch')
    if not re.fullmatch(r'[0-9a-f]{40}', manifest['sourceCommit']):
        raise ValueError('sourceCommit must be a full upstream commit')
    data = source.read_bytes() if source else fetch_pinned(manifest)
    digest = validate(data, manifest, manifest['licenseSha256'])
    target = target or ROOT / 'dist'
    target.mkdir(parents=True, exist_ok=True)
    archive = target / manifest['asset']
    archive.write_bytes(data)
    receipt = {**manifest, 'status': 'confirmed', 'unmodifiedUpstreamArchive': True}
    archive.with_suffix('.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    output({'asset': archive.as_posix(), 'receipt': archive.with_suffix('.json').as_posix(), 'version': manifest['version'].removeprefix('v'), 'notes': manifest['releaseNotes']})
    return receipt

def release_gate(manifest, environment):
    if environment.get('RELEASE_TAG') != manifest['version']:
        raise ValueError('release tag does not match the selected upstream version')
    acceptance = manifest.get('acceptance') or {}
    if acceptance.get('sha256') != manifest['sha256']:
        raise ValueError(f'package has no in-game acceptance: record acceptance.sha256={manifest["sha256"]} in distribution.json after the game test, found {acceptance.get("sha256") or "absent"}')
    if acceptance.get('gameBuild') != manifest.get('gameBuild'):
        raise ValueError(f'acceptance game build {acceptance.get("gameBuild") or "absent"} differs from distribution.json gameBuild {manifest.get("gameBuild")}')
    if not str(acceptance.get('evidence', '')).strip():
        raise ValueError('acceptance.evidence is empty; describe the game test that passed')
    publish = environment.get('PUBLISH_NEXUS', 'false')
    if publish not in {'true', 'false'}:
        raise ValueError('PUBLISH_NEXUS must be true or false')
    group, mod_id = environment.get('NEXUS_FILE_GROUP_ID', ''), environment.get('NEXUS_MOD_ID', '')
    if group and not re.fullmatch(r'[1-9][0-9]*', group):
        raise ValueError('NEXUS_FILE_GROUP_ID must be the numeric API File ID')
    if mod_id and not re.fullmatch(r'[1-9][0-9]*', mod_id):
        raise ValueError('NEXUS_MOD_ID must be the numeric API Unique Mod ID')
    ready = publish == 'true' and bool(group)
    if ready and not environment.get('NEXUS_API_KEY'):
        raise ValueError('Nexus target configured but NEXUSMODS_API_KEY is unavailable')
    status = 'configured' if ready else 'deliberate skip: Nexus upload not requested' if publish == 'false' else 'deliberate skip: first loader upload/file-group ID pending'
    if ready and not mod_id:
        print('warn: Nexus changelog tab skipped because NEXUS_MOD_ID is absent', file=sys.stderr)
    return {'nexus_ready': ready, 'nexus_status': status, 'mod_id': mod_id}

def latest_basic(assets):
    candidates = [asset for asset in assets if ASSET_PATTERN.fullmatch(asset['name'])]
    if not candidates:
        raise ValueError('upstream release has no recognizable basic asset')
    return max(candidates, key=lambda asset: (asset['created_at'], asset['id']))

def version_key(version):
    match = VERSION_PATTERN.fullmatch(version)
    if not match:
        raise ValueError(f'unrecognized UE4SS version: {version}')
    return tuple(int(part or 0) for part in match.groups())

def license_digest(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return hashlib.sha256(archive.read('ue4ss/LICENSE').replace(b'\r\n', b'\n')).hexdigest()

def pull_request_body(manifest, proposal, release_url, license_changed):
    lines = [
        f'New stable UE4SS release: [{proposal["version"]}]({release_url}). Selected now: {manifest["version"]}.',
        '',
        '## Before merging',
        '',
        f'1. Test the ZIP in game (game build {proposal["gameBuild"]}): game start, the Cabin mods load, one round of gameplay, Vortex install and purge. The ZIP is the `ue4ss-upstream-candidate` artifact of this run and `{proposal["url"]}`.',
        f'2. Add `"acceptance": {{"sha256": "{proposal["sha256"]}", "gameBuild": "{proposal["gameBuild"]}", "evidence": "<what passed>"}}` to `distribution.json` on this branch.',
        '3. Merge. The merge publishes the GitHub release, the Nexus file and the Discord announcement.',
    ]
    if license_changed:
        lines += ['', f'The upstream license changed. Compare it with `licenses/UE4SS-MIT.txt` and update that file: new SHA-256 {proposal["licenseSha256"]}.']
    return '\n'.join(lines) + '\n'

def candidate(manifest, write=False):
    release = json.loads(get(STABLE_URL, api=True))
    asset = latest_basic(release['assets'])
    digest = asset.get('digest', '')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest or ''):
        raise ValueError(f'upstream basic asset {asset["name"]} has no usable SHA-256 digest')
    version = ASSET_PATTERN.fullmatch(asset['name'])[1]
    if digest.removeprefix('sha256:') == manifest['sha256'] or version_key(version) <= version_key(manifest['version']):
        print(f'info: newest stable upstream release {version} is not newer than the selected {manifest["version"]}')
        output({'changed': False})
        return {'status': 'unchanged', 'asset': asset['name']}
    commit = json.loads(get(f'{UPSTREAM}/commits/{release["tag_name"]}', api=True))['sha']
    proposal = {key: value for key, value in manifest.items() if key != 'acceptance'}
    proposal.update({'version': version, 'assetId': asset['id'], 'asset': asset['name'], 'url': asset['browser_download_url'],
                     'sha256': digest.removeprefix('sha256:'), 'bytes': asset['size'], 'sourceCommit': commit,
                     'releaseNotes': manifest['releaseNotes'].replace(manifest['version'], version)})
    data = get(proposal['url'])
    validate(data, proposal)
    proposal['licenseSha256'] = license_digest(data)
    license_changed = proposal['licenseSha256'] != manifest['licenseSha256']
    if license_changed:
        print(f'warn: upstream license of {version} differs from the selected one; the pull request asks for a license review', file=sys.stderr)
    directory = ROOT / 'dist/candidate'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / proposal['asset']).write_bytes(data)
    (directory / 'distribution.json').write_text(json.dumps(proposal, indent=2) + '\n', encoding='utf-8')
    (directory / 'pull-request.md').write_text(pull_request_body(manifest, proposal, release['html_url'], license_changed), encoding='utf-8')
    if write:
        (ROOT / 'distribution.json').write_text(json.dumps(proposal, indent=2) + '\n', encoding='utf-8')
        print(f'info: distribution.json now selects {version}; in-game acceptance is pending')
    output({'changed': True, 'version': version})
    return proposal

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['prepare', 'preflight', 'candidate'])
    parser.add_argument('--source', type=Path)
    parser.add_argument('--write', action='store_true', help='candidate: also update distribution.json')
    args = parser.parse_args()
    manifest = json.loads((ROOT / 'distribution.json').read_text(encoding='utf-8'))
    if args.operation == 'candidate':
        report = candidate(manifest, args.write)
    elif args.operation == 'preflight':
        report = release_gate(manifest, os.environ)
        output(report)
    else:
        report = prepare(manifest, args.source)
    print(json.dumps(report, indent=2))

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(f'error: UE4SS distribution {sys.argv[1:2]}: {error}') from error
