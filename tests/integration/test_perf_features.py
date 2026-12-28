"""Integration tests for Phase 3B/3C performance features."""
import json
import os
import threading
from pathlib import Path
from unittest.mock import patch
from PIL import Image

from backend.media.preview_generator import PreviewGenerator
from backend.media.metadata_reader import MetadataReader
from backend.auth.jwt import JWTManager


def _bearer_headers():
    token = JWTManager('test-secret-key').create_token('testuser')['token']
    return {'Authorization': f'Bearer {token}'}


def _touch_jpg(path: Path):
    from PIL import Image
    Image.new('RGB', (4, 4), color='white').save(path, format='JPEG')


def test_get_cache_path_is_finegrained(tmp_path):
    img_path = tmp_path / 'fine.jpg'
    _touch_jpg(img_path)
    gen = PreviewGenerator(str(tmp_path))
    first = gen._get_cache_path(str(img_path), 'thumb')
    with open(img_path, 'ab') as f:
        f.write(b'\0')
    assert first != gen._get_cache_path(str(img_path), 'thumb')


def test_concurrent_generation_singleflight(tmp_path):
    img_path = tmp_path / 'sample.jpg'
    _touch_jpg(img_path)
    gen = PreviewGenerator(str(tmp_path / 'cache'))
    results = []
    errors = []

    def worker():
        try:
            results.append(gen.generate_image_thumbnail(str(img_path)))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors
    assert len(results) == 4
    assert len(set(results)) == 1
    assert results[0] and Path(results[0]).exists()
    with Image.open(results[0]) as im:
        im.verify()


def test_list_media_limit_offset_returns_correct_slices(client, temp_dir, monkeypatch):
    photos = Path(temp_dir) / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    for name in ['a.jpg', 'b.jpg', 'c.jpg']:
        _touch_jpg(photos / name)

    monkeypatch.setattr('backend.libraries.routes.get_cached_metadata', lambda *a, **k: None)
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata_batch', lambda *a, **k: {})

    resp = client.get('/api/libraries/testlib/folders/testlib|/media?reviewStatus=all&limit=2&offset=1',
                      headers=_bearer_headers())
    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list) and len(data) == 2
    assert {item['filename'] for item in data} == {'b.jpg', 'c.jpg'}


def test_batch_hydration_single_exiftool_call(client, temp_dir, monkeypatch):
    photos = Path(temp_dir) / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    for name in ['a.jpg', 'b.jpg']:
        _touch_jpg(photos / name)

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        payload = [
            {'SourceFile': p, 'XMP:PhotoMeditReviewStatus': 'reviewed'}
            for p in cmd if p.endswith('.jpg')
        ]
        class R:
            returncode = 0
            stdout = json.dumps(payload)
        return R()

    monkeypatch.setattr('backend.media.metadata_reader.subprocess.run', fake_run)

    resp = client.get('/api/libraries/testlib/folders/testlib|/media?reviewStatus=reviewed',
                      headers=_bearer_headers())
    assert resp.status_code == 200
    data = resp.get_json()
    assert {item['filename'] for item in data} == {'a.jpg', 'b.jpg'}
    assert all(item['reviewStatus'] == 'reviewed' for item in data)
    assert len(calls) == 1
    assert (Path(temp_dir) / 'thumbnails' / 'metadata_index.sqlite').exists()

def test_derivative_conditional_etag_returns_304(client, temp_dir):
    """Preview responses honor If-None-Match with a strong ETag."""
    photos = Path(temp_dir) / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    _touch_jpg(photos / 'a.jpg')

    headers = _bearer_headers()
    resp = client.get('/api/libraries/testlib/folders/testlib|/media?reviewStatus=all', headers=headers)
    assert resp.status_code == 200
    media_id = resp.get_json()[0]['id']
    url = f"/api/media/{media_id.replace('|', '%7C')}/preview"

    first = client.get(url, headers=headers)
    assert first.status_code == 200
    assert first.headers.get('ETag')
    second = client.get(url, headers={**headers, 'If-None-Match': first.headers['ETag']})
    assert second.status_code == 304


def test_list_media_exposes_boolean_flags(client, temp_dir, monkeypatch):
    """Cached/hydrated metadata must populate hasSubject/hasNotes/hasPeople."""
    photos = Path(temp_dir) / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    _touch_jpg(photos / 'a.jpg')

    meta = {
        'subject': 'Holiday',
        'notes': 'Fun day',
        'people': ['Alice'],
        'reviewStatus': 'reviewed',
    }
    monkeypatch.setattr('backend.libraries.routes.get_cached_metadata', lambda *a, **k: None)
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata_batch',
                        lambda *a, **k: {str(photos / 'a.jpg'): meta})

    resp = client.get('/api/libraries/testlib/folders/testlib|/media?reviewStatus=reviewed',
                      headers=_bearer_headers())
    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data) == 1
    assert data[0]['hasSubject'] is True
    assert data[0]['hasNotes'] is True
    assert data[0]['hasPeople'] is True
    assert data[0]['reviewStatus'] == 'reviewed'


def test_update_media_passes_is_image_and_validates_tags(client, temp_dir, monkeypatch):
    """PATCH media must not crash on undefined is_image and must validate tag names."""
    from backend.media.metadata_writer import MetadataWriter
    photos = Path(temp_dir) / 'photos'
    photos.mkdir(parents=True, exist_ok=True)
    _touch_jpg(photos / 'a.jpg')

    # Unsafe tag names (argfile line injection) must be rejected without running exiftool
    assert MetadataWriter.write_metadata(str(photos / 'a.jpg'), {'XMP:Title\n-overwrite_original': 'bad'}, True) is False

    captured = {}

    def fake_write(path, metadata, is_image):
        captured['path'] = path
        captured['metadata'] = metadata
        captured['is_image'] = is_image
        return True

    monkeypatch.setattr('backend.media.routes.MetadataWriter.write_metadata', fake_write)
    monkeypatch.setattr(MetadataReader, 'read_logical_metadata',
                        lambda *a, **k: {'subject': 'Holiday', 'reviewStatus': 'reviewed'})

    resp = client.patch('/api/media/testlib%7Ca.jpg',
                        json={'subject': 'Holiday', 'markReviewed': True},
                        headers=_bearer_headers())
    assert resp.status_code == 200
    assert captured['is_image'] is True
    assert captured['metadata']['reviewStatus'] == 'reviewed'


def test_cached_metadata_replace_on_conflict(temp_dir):
    """Repeated cache writes for the same file key replace rather than duplicate."""
    from backend.media.metadata_cache import get_cached_metadata, set_cached_metadata
    cache = str(Path(temp_dir) / 'cache')
    path = str(Path(temp_dir) / 'a.jpg')
    set_cached_metadata(cache, path, 123, 456, {'reviewStatus': 'unreviewed'})
    set_cached_metadata(cache, path, 123, 456, {'reviewStatus': 'reviewed'})
    assert get_cached_metadata(cache, path, 123, 456) == {'reviewStatus': 'reviewed'}


def test_raw_uses_embedded_jpeg_preview(tmp_path, monkeypatch):
    """RAW thumbnails/previews must use the camera-embedded JPEG when large enough."""
    import io
    import rawpy

    raw_path = tmp_path / 'PC153686.ORF'
    raw_path.write_bytes(b'fake raw container')
    buf = io.BytesIO()
    Image.new('RGB', (2400, 1800), color=(12, 34, 56)).save(buf, format='JPEG', quality=90)
    embedded = buf.getvalue()

    class FakeRaw:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def extract_thumb(self):
            class Thumb:
                format = rawpy.ThumbFormat.JPEG
                data = embedded
            return Thumb()
        def postprocess(self, **kwargs):
            raise AssertionError('postprocess should not run when embedded JPEG is usable')

    monkeypatch.setattr('backend.media.preview_generator.rawpy.imread', lambda p: FakeRaw())
    gen = PreviewGenerator(str(tmp_path / 'cache'))

    thumb = gen.generate_image_thumbnail(str(raw_path), (512, 512))
    preview = gen.generate_preview(str(raw_path), True, (2048, 2048))
    assert thumb and preview
    with Image.open(thumb) as im:
        assert im.size == (512, 384)
        assert im.getpixel((256, 192))[0] < 40  # dark embedded preview, not white fallback
    with Image.open(preview) as im:
        assert im.size == (2048, 1536)
        assert im.getpixel((1024, 768))[0] < 40


def test_raw_falls_back_to_postprocess_when_embedded_missing_or_small(tmp_path, monkeypatch):
    """Small or missing embedded previews fall back to full rawpy development."""
    import io
    import numpy as np
    import rawpy

    raw_path = tmp_path / 'small.ORF'
    raw_path.write_bytes(b'fake raw container')
    buf = io.BytesIO()
    Image.new('RGB', (160, 120), color=(0, 0, 0)).save(buf, format='JPEG')

    calls = []

    class FakeRaw:
        def __init__(self, thumb_bytes):
            self.thumb_bytes = thumb_bytes
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def extract_thumb(self):
            if self.thumb_bytes is None:
                raise rawpy.LibRawNoThumbnailError('no thumb')
            class Thumb:
                format = rawpy.ThumbFormat.JPEG
                data = self.thumb_bytes
            return Thumb()
        def postprocess(self, **kwargs):
            calls.append(kwargs)
            return np.full((900, 1200, 3), (200, 100, 50), dtype=np.uint8)

    for thumb_bytes in (buf.getvalue(), None):
        calls.clear()
        monkeypatch.setattr('backend.media.preview_generator.rawpy.imread',
                            lambda p, b=thumb_bytes: FakeRaw(b))
        gen = PreviewGenerator(str(tmp_path / 'cache'))
        out = gen.generate_preview(str(raw_path), True, (2048, 2048))
        assert out and Path(out).exists()
        assert len(calls) == 1
        with Image.open(out) as im:
            assert im.size == (1200, 900)
            assert im.getpixel((600, 450)) == (200, 100, 50)
        # Fresh cache path per variant so the second case actually regenerates
        raw_path.write_bytes(b'fake raw container v' + str(len(calls)).encode())
