"""Regression tests for same-basename RAW+JPG pair handling."""
import json
import os
from flask import current_app
from pathlib import Path
from PIL import Image
from backend.auth.jwt import JWTManager
from backend.libraries.filesystem import scan_media_files
from backend.media.metadata_reader import MetadataReader, merge_logical_metadata
from backend.media.metadata_writer import MetadataWriter
from backend.media.pairing import find_pair, find_pairs_in_folder, pair_paths


def _bearer_headers():
    token = JWTManager('test-secret-key').create_token('testuser')['token']
    return {'Authorization': f'Bearer {token}', 'Origin': 'http://localhost:3000'}


def _touch_jpg(path: Path):
    Image.new('RGB', (16, 16), color='white').save(path, format='JPEG')


def _touch_files(folder: Path, names):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        path = folder / name
        if path.suffix.lower() in ('.jpg', '.jpeg'):
            _touch_jpg(path)
        else:
            path.write_bytes(b'raw-bytes')
    return folder


def test_pair_detection_requires_exactly_one_jpg_and_one_raw(tmp_path):
    _touch_files(tmp_path, ['DSC_0001.JPG', 'DSC_0001.NEF', 'SOLO.ORF', 'OTHER.JPG'])
    pairs = find_pairs_in_folder(str(tmp_path))
    assert set(pairs) == {'dsc_0001'}
    assert Path(pairs['dsc_0001'][0]).name == 'DSC_0001.JPG'
    assert Path(pairs['dsc_0001'][1]).name == 'DSC_0001.NEF'
    assert find_pair(str(tmp_path / 'DSC_0001.NEF')) == pairs['dsc_0001']
    assert pair_paths(str(tmp_path / 'DSC_0001.NEF')) == list(pairs['dsc_0001'])

    # Ambiguous: two JPGs share a stem with one RAW -> no pair
    _touch_files(tmp_path, ['AMB.JPG', 'AMB.jpg', 'AMB.ORF'])
    assert 'amb' not in find_pairs_in_folder(str(tmp_path))
    assert find_pair(str(tmp_path / 'AMB.JPG')) is None
    assert pair_paths(str(tmp_path / 'AMB.JPG')) == [str(tmp_path / 'AMB.JPG')]

    # Ambiguous: two RAWs share a stem with one JPG -> no pair
    _touch_files(tmp_path, ['TWO.JPG', 'TWO.ORF', 'TWO.NEF'])
    assert 'two' not in find_pairs_in_folder(str(tmp_path))
    assert find_pair(str(tmp_path / 'TWO.JPG')) is None


def test_scan_media_files_hides_only_paired_raws(tmp_path):
    _touch_files(tmp_path, ['A.JPG', 'A.ORF', 'B.NEF', 'C.JPG', 'C.jpg', 'C.ORF'])
    names = {item['filename'] for item in scan_media_files(str(tmp_path))}
    assert names == {'A.JPG', 'B.NEF', 'C.JPG', 'C.jpg', 'C.ORF'}


def test_merge_fallback_and_explicit_clear(tmp_path, monkeypatch):
    _touch_files(tmp_path, ['P.JPG', 'P.ORF'])
    jpg, raw = str(tmp_path / 'P.JPG'), str(tmp_path / 'P.ORF')
    store = {
        jpg: {'subject': '', 'notes': None, 'people': [], 'reviewStatus': 'unreviewed'},
        raw: {'subject': 'Holiday', 'notes': 'Beach', 'people': ['Alice'], 'reviewStatus': 'reviewed'},
    }
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata', lambda p: store.get(p, {}))
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata_batch',
                        lambda paths, *a, **k: {p: store.get(p, {}) for p in paths})

    from backend.media.metadata_reader import read_effective_logical_metadata
    effective = read_effective_logical_metadata(jpg)
    assert effective['subject'] == 'Holiday'
    assert effective['notes'] == 'Beach'
    assert effective['people'] == ['Alice']
    assert effective['reviewStatus'] == 'reviewed'

    # Intentionally clearing fields writes empty values to BOTH files, so the
    # old RAW values must not reappear through fallback.
    for path in (jpg, raw):
        store[path] = {'subject': '', 'notes': '', 'people': [], 'reviewStatus': 'unreviewed'}
    cleared = read_effective_logical_metadata(jpg)
    assert cleared['subject'] == ''
    assert cleared['notes'] == ''
    assert cleared['people'] == []
    assert cleared['reviewStatus'] == 'unreviewed'


def test_list_media_shows_jpg_with_raw_fallback_and_mirrored_flag(client, temp_dir, monkeypatch):
    photos = _touch_files(Path(temp_dir) / 'photos', ['P.JPG', 'P.ORF'])
    jpg, raw = str(photos / 'P.JPG'), str(photos / 'P.ORF')
    store = {
        jpg: {'subject': '', 'reviewStatus': 'unreviewed'},
        raw: {'subject': 'Holiday', 'reviewStatus': 'reviewed'},
    }
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata', lambda p: store.get(p, {}))
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata_batch',
                        lambda paths, *a, **k: {p: store.get(p, {}) for p in paths})
    (photos / 'corrections.csv').write_text(
        'filename,username,correction_notes,flagged_at,cleared_at\n'
        'P.ORF,admin,check colors,2026-01-01T00:00:00Z,\n'
    )

    resp = client.get('/api/libraries/testlib/folders/testlib|/media?reviewStatus=reviewed',
                      headers=_bearer_headers())
    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data) == 1
    assert data[0]['filename'] == 'P.JPG'
    assert data[0]['hasSubject'] is True
    assert data[0]['reviewStatus'] == 'reviewed'
    assert data[0]['correctionNeeded'] is True
    assert data[0]['correctionNotes'] == 'check colors'


def test_update_media_syncs_both_files_and_refreshes_cache(client, temp_dir, monkeypatch):
    photos = _touch_files(Path(temp_dir) / 'photos', ['P.JPG', 'P.ORF'])
    jpg, raw = str(photos / 'P.JPG'), str(photos / 'P.ORF')
    store = {jpg: {}, raw: {}}
    written = []

    def fake_write(path, metadata, is_image):
        written.append((path, dict(metadata), is_image))
        # Simulate exiftool clearing / writing each requested field on that file
        for key, value in metadata.items():
            if key == 'people':
                store[path][key] = list(value)
            elif key == 'reviewStatus':
                store[path][key] = value
            else:
                store[path][key] = value
        return True

    monkeypatch.setattr('backend.media.routes.MetadataWriter.write_metadata', fake_write)
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata', lambda p: store.get(p, {}))
    monkeypatch.setattr('backend.media.routes.set_cached_metadata',
                        lambda *a, **k: None)

    resp = client.patch('/api/media/testlib%7CP.JPG',
                        json={'subject': 'Trip', 'notes': '', 'people': [], 'reviewStatus': 'reviewed'},
                        headers=_bearer_headers())
    assert resp.status_code == 200, resp.get_json()
    assert {Path(p).name for p, _, _ in written} == {'P.JPG', 'P.ORF'}
    assert all(meta == written[0][1] for _, meta, _ in written)
    assert store[raw]['subject'] == 'Trip'
    assert store[raw]['notes'] == ''
    assert store[raw]['reviewStatus'] == 'reviewed'

    # The visible JPG must not resurrect old RAW values when intentionally cleared
    resp = client.patch('/api/media/testlib%7CP.JPG',
                        json={'subject': '', 'people': [], 'reviewStatus': 'unreviewed'},
                        headers=_bearer_headers())
    assert resp.status_code == 200, resp.get_json()
    assert store[jpg]['subject'] == '' and store[raw]['subject'] == ''
    assert store[jpg]['reviewStatus'] == 'unreviewed' and store[raw]['reviewStatus'] == 'unreviewed'

    # Correction flags mirrored to both filenames
    resp = client.patch('/api/media/testlib%7CP.JPG',
                        json={'correctionNeeded': True, 'correctionNotes': 'color'},
                        headers=_bearer_headers())
    assert resp.status_code == 200
    csv_text = (photos / 'corrections.csv').read_text()
    assert 'P.JPG,testuser,color' in csv_text and 'P.ORF,testuser,color' in csv_text


def test_update_media_partial_failure_does_not_claim_success(client, temp_dir, monkeypatch):
    photos = _touch_files(Path(temp_dir) / 'photos', ['P.JPG', 'P.ORF'])
    store = {str(photos / 'P.JPG'): {}, str(photos / 'P.ORF'): {}}
    written = []

    def fake_write(path, metadata, is_image):
        written.append((Path(path).name, 'ok' if Path(path).suffix.lower() == '.jpg' else 'fail'))
        if Path(path).suffix.lower() == '.jpg':
            store[path].update(metadata)
            return True
        return False

    monkeypatch.setattr('backend.media.routes.MetadataWriter.write_metadata', fake_write)
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata', lambda p: store.get(p, {}))
    monkeypatch.setattr('backend.media.routes.set_cached_metadata', lambda *a, **k: None)

    resp = client.patch('/api/media/testlib%7CP.JPG', json={'subject': 'Trip'},
                        headers=_bearer_headers())
    assert resp.status_code == 500
    assert resp.get_json()['failedFiles'] == ['P.ORF']
    # Best-effort rollback attempted on the successful sibling
    assert written[-1] == ('P.JPG', 'ok')


def test_reject_moves_both_files_and_sidecars(client, temp_dir):
    photos = _touch_files(Path(temp_dir) / 'photos', ['P.JPG', 'P.ORF'])
    (photos / 'P.JPG.xmp').write_text('<xmp/>')
    (photos / 'P.ORF.xmp').write_text('<xmp/>')

    resp = client.post('/api/media/testlib%7CP.JPG/reject', headers=_bearer_headers())
    assert resp.status_code == 200
    rejected = Path(temp_dir) / 'photos' / '.rejected'
    assert {p.name for p in rejected.iterdir()} == {
        'P.JPG', 'P.ORF', 'P.JPG.xmp', 'P.ORF.xmp'
    }
    assert not (photos / 'P.ORF').exists()


def test_publish_expands_pair_to_both_files(client, temp_dir, monkeypatch):
    photos = _touch_files(Path(temp_dir) / 'photos', ['P.JPG', 'P.ORF'])
    dam = Path(temp_dir) / 'dam'
    dam.mkdir()
    captured = {}

    def fake_publish_multiple(source_paths, dam_folder_path, dam_name, username):
        captured['paths'] = source_paths
        return {'success': True, 'results': []}

    monkeypatch.setattr('backend.publish.routes.publish_multiple', fake_publish_multiple)
    # Enable DAM on the live app config
    with client.application.app_context():
        cfg = current_app.config.get('PHOTOMEDIT_CONFIG')
        monkeypatch.setattr(cfg, 'dam_enabled', True)
        monkeypatch.setattr(cfg, 'dam_folder_path', str(dam))
        monkeypatch.setattr(cfg, 'dam_name', 'Immich')

    resp = client.post('/api/publish', json={'mediaIds': ['testlib|P.JPG']},
                       headers=_bearer_headers())
    assert resp.status_code == 200, resp.get_json()
    assert {Path(p).name for p in captured['paths']} == {'P.JPG', 'P.ORF'}


def test_metadata_writer_tag_mapping_and_clearing(tmp_path, monkeypatch):
    img = tmp_path / 'P.JPG'
    _touch_jpg(img)
    captured = []

    def fake_run(cmd, **kwargs):
        captured.append(cmd)
        argfile = cmd[cmd.index('-@') + 1]
        lines = Path(argfile).read_text().splitlines()
        captured.append(lines)
        class R:
            returncode = 0
            stderr = ''
        return R()

    monkeypatch.setattr('backend.media.metadata_writer.subprocess.run', fake_run)
    assert MetadataWriter.write_metadata(str(img), {
        'subject': 'Trip', 'notes': 'Fun', 'people': ['Alice', 'Bob'],
        'locationName': 'Peru', 'reviewStatus': 'reviewed',
        'locationCoords': {'lat': -12.0, 'lon': -77.0},
    }, True) is True
    lines = captured[-1]
    assert '-XMP:Title=Trip' in lines and '-IPTC:ObjectName=Trip' in lines
    assert '-XMP:Description=Fun' in lines
    assert '-XMP:Subject=Alice' in lines and '-XMP:Subject=Bob' in lines
    assert '-XMP:Location=Peru' in lines
    assert '-XMP:UserComment=PhotoMedit:reviewed' in lines
    assert '-EXIF:GPSLatitude=-12.0' in lines

    assert MetadataWriter.write_metadata(str(img), {
        'subject': '', 'notes': '', 'people': [], 'reviewStatus': 'unreviewed',
    }, True) is True
    cleared = captured[-1]
    assert '-XMP:Title=' in cleared and '-XMP:Description=' in cleared
    assert '-XMP:Subject=' in cleared and '-XMP:UserComment=PhotoMedit:unreviewed' in cleared

    assert MetadataWriter.write_metadata(str(img), {'XMP:Title\n-overwrite_original': 'bad'}, True) is False
