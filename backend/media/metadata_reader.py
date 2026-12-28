"""Metadata reader using exiftool."""
import subprocess
import json
import os
from pathlib import Path
from typing import Dict, Any, List, Optional
from backend.utils.sidecar import read_sidecar

LOGICAL_METADATA_ARGS = ['-XMP:All', '-IPTC:All', '-EXIF:DateTimeOriginal', '-EXIF:ImageDescription', '-XMP:UserComment']

class MetadataReader:
    """Read metadata from media files using exiftool."""

    @staticmethod
    def _run_exiftool(file_path: str, args: list = None) -> Optional[Dict[str, Any]]:
        """Run exiftool and return JSON output."""
        if args is None:
            args = []

        try:
            cmd = ['exiftool', '-j', '-struct', '-G'] + args + [file_path]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30
            )

            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout)
                if data and len(data) > 0:
                    return data[0]
        except Exception:
            pass

        return None

    @staticmethod
    def read_technical_metadata(file_path: str) -> Dict[str, Any]:
        """Read technical metadata (read-only fields)."""
        metadata = {}

        exif_data = MetadataReader._run_exiftool(file_path)
        if not exif_data:
            return metadata

        # Extract technical fields
        metadata['fileSize'] = exif_data.get('File:FileSize')
        metadata['mimeType'] = exif_data.get('File:MIMEType')

        # Image-specific
        if 'EXIF:ImageWidth' in exif_data:
            metadata['width'] = exif_data.get('EXIF:ImageWidth')
            metadata['height'] = exif_data.get('EXIF:ImageHeight')
            metadata['orientation'] = exif_data.get('EXIF:Orientation')
            metadata['colorSpace'] = exif_data.get('EXIF:ColorSpace')
            metadata['make'] = exif_data.get('EXIF:Make')
            metadata['model'] = exif_data.get('EXIF:Model')
            metadata['iso'] = exif_data.get('EXIF:ISO')
            metadata['fNumber'] = exif_data.get('EXIF:FNumber')
            metadata['exposureTime'] = exif_data.get('EXIF:ExposureTime')
            metadata['focalLength'] = exif_data.get('EXIF:FocalLength')

        # Video-specific
        if 'QuickTime:VideoFrameRate' in exif_data:
            metadata['width'] = exif_data.get('QuickTime:ImageWidth') or exif_data.get('Track1:VideoFrameSize', '').split('x')[0]
            metadata['height'] = exif_data.get('QuickTime:ImageHeight') or exif_data.get('Track1:VideoFrameSize', '').split('x')[-1]
            metadata['frameRate'] = exif_data.get('QuickTime:VideoFrameRate')
            metadata['duration'] = exif_data.get('QuickTime:Duration')
            metadata['codec'] = exif_data.get('QuickTime:CompressorID')

        return metadata

    @staticmethod
    def _parse_logical_metadata(exif_data: Dict[str, Any]) -> Dict[str, Any]:
        """Parse logical metadata from exiftool output."""
        metadata = {}

        # Event date
        event_date = (
            exif_data.get('EXIF:DateTimeOriginal') or
            exif_data.get('XMP:DateCreated') or
            exif_data.get('IPTC:DateCreated')
        )
        if event_date:
            metadata['eventDate'] = event_date

        # Custom PhotoMedit fields from XMP
        metadata['eventDateDisplay'] = exif_data.get('XMP:PhotoMeditEventDateDisplay')
        metadata['eventDatePrecision'] = exif_data.get('XMP:PhotoMeditEventDatePrecision', 'UNKNOWN')
        metadata['eventDateApproximate'] = exif_data.get('XMP:PhotoMeditEventDateApproximate', 'false').lower() == 'true'

        # Subject/Title
        metadata['subject'] = (
            exif_data.get('XMP:Title') or
            exif_data.get('IPTC:ObjectName') or
            exif_data.get('EXIF:XPTitle')
        )

        # Notes/Description
        metadata['notes'] = (
            exif_data.get('XMP:Description') or
            exif_data.get('IPTC:Caption-Abstract') or
            exif_data.get('EXIF:ImageDescription')
        )

        # People (from keywords/subjects)
        people = []
        keywords = exif_data.get('XMP:Subject') or exif_data.get('IPTC:Keywords') or []
        if isinstance(keywords, str):
            keywords = [keywords]
        for kw in keywords:
            if kw and isinstance(kw, str):
                people.extend(part.strip() for part in kw.split(',') if part.strip())
        metadata['people'] = people

        # Location
        metadata['locationName'] = exif_data.get('XMP:Location') or exif_data.get('IPTC:Location')

        # GPS coordinates
        lat = exif_data.get('EXIF:GPSLatitude')
        lon = exif_data.get('EXIF:GPSLongitude')
        if lat and lon:
            metadata['locationCoords'] = {'lat': float(lat), 'lon': float(lon)}

        # Review status (PhotoMedit prefix in XMP:UserComment, or legacy custom tag)
        user_comment = exif_data.get('XMP:UserComment') or ''
        if isinstance(user_comment, str) and user_comment.startswith('PhotoMedit:'):
            metadata['reviewStatus'] = user_comment.split(':', 1)[1].strip().lower()
        else:
            metadata['reviewStatus'] = exif_data.get('XMP:PhotoMeditReviewStatus', 'unreviewed')

        return metadata

    @staticmethod
    def read_logical_metadata(file_path: str) -> Dict[str, Any]:
        """Read logical metadata (editable fields)."""
        # Check sidecar first
        sidecar_content = read_sidecar(file_path)
        if sidecar_content:
            # Parse XMP from sidecar (simplified - in production use proper XMP parser)
            # For now, we'll read from exiftool which handles XMP
            pass

        exif_data = MetadataReader._run_exiftool(file_path, LOGICAL_METADATA_ARGS)
        if not exif_data:
            return {}

        # Parse logical metadata using shared helper
        return MetadataReader._parse_logical_metadata(exif_data)

    @staticmethod
    def read_logical_metadata_batch(file_paths: List[str], args: list = None) -> Dict[str, Any]:
        """Read logical metadata for multiple files in one exiftool call."""
        if not file_paths:
            return {}
        if args is None:
            args = list(LOGICAL_METADATA_ARGS)
        cmd = ['exiftool', '-j', '-struct', '-G'] + args + list(file_paths)
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout)
                path_to_metadata = {}
                for entry in data:
                    path = entry.get('SourceFile')
                    if path:
                        path_to_metadata[path] = MetadataReader._parse_logical_metadata(entry)
                return path_to_metadata
        except Exception:
            pass
        return {}

# --------------------------------------------------------------------------- #
# Pair-aware effective logical metadata (JPG falls back to paired RAW)
# --------------------------------------------------------------------------- #
import os as _os
from backend.media.pairing import find_pair as _find_pair, find_pairs_in_folder as _find_pairs_in_folder
from backend.media.metadata_cache import (
    get_cached_metadata as _get_cached_metadata,
    set_cached_metadata as _set_cached_metadata,
)

_FALLBACK_FIELDS = (
    'eventDate', 'eventDateDisplay', 'subject', 'notes', 'people',
    'locationName', 'locationCoords', 'reviewStatus',
)


def _is_blank(value) -> bool:
    return value is None or value == '' or value == [] or value == {}


def _blank_for_field(field: str, value) -> bool:
    if field == 'reviewStatus':
        return value in (None, '', 'unreviewed')
    if field == 'eventDatePrecision':
        return value in (None, '', 'UNKNOWN')
    return _is_blank(value)


def merge_logical_metadata(primary: dict, fallback: dict) -> dict:
    """Fill blank logical fields of *primary* from *fallback* (field by field)."""
    merged = dict(primary or {})
    for field in _FALLBACK_FIELDS + ('eventDatePrecision',):
        if _blank_for_field(field, merged.get(field)) and not _blank_for_field(field, (fallback or {}).get(field)):
            merged[field] = fallback[field]
    return merged


def _needs_raw_fallback(primary: dict) -> bool:
    return any(_blank_for_field(field, primary.get(field)) for field in _FALLBACK_FIELDS + ('eventDatePrecision',))


def _read_cached_or_exif(media_path: str, cache_root: str | None,
                         fetched: dict | None = None) -> dict:
    """Read per-file logical metadata from cache or exiftool, populating the cache."""
    if fetched is not None and media_path in fetched:
        return fetched[media_path]
    if cache_root:
        try:
            st = _os.stat(media_path)
            cached = _get_cached_metadata(cache_root, media_path, st.st_mtime_ns, st.st_size)
            if cached is not None:
                return cached
        except OSError:
            pass
    return {}


def _cache_file_metadata(media_path: str, cache_root: str | None, meta: dict) -> None:
    if not cache_root or not meta:
        return
    try:
        st = _os.stat(media_path)
        _set_cached_metadata(cache_root, media_path, st.st_mtime_ns, st.st_size, meta)
    except OSError:
        pass


def read_effective_logical_metadata(media_path: str, cache_root: str | None = None) -> dict:
    """Read logical metadata for a file, falling back to its paired RAW when blank."""
    primary = _read_cached_or_exif(media_path, cache_root)
    if not primary:
        primary = MetadataReader.read_logical_metadata(media_path)
        _cache_file_metadata(media_path, cache_root, primary)
    pair = _find_pair(media_path)
    if pair and _os.path.abspath(media_path) == _os.path.abspath(pair[0]):
        raw_meta = _read_cached_or_exif(pair[1], cache_root)
        if not raw_meta:
            raw_meta = MetadataReader.read_logical_metadata(pair[1])
            _cache_file_metadata(pair[1], cache_root, raw_meta)
        return merge_logical_metadata(primary, raw_meta)
    return primary


def read_effective_logical_metadata_batch(file_paths: list[str],
                                          cache_root: str | None = None) -> dict[str, dict]:
    """Batch version of read_effective_logical_metadata; returns path -> metadata."""
    fetched: dict[str, dict] = {}
    needed: list[str] = []
    path_pairs: dict[str, tuple[str, str] | None] = {}
    folder_pairs: dict[str, dict] = {}

    for media_path in file_paths:
        primary = _read_cached_or_exif(media_path, cache_root, fetched)
        if not primary:
            needed.append(media_path)
        abs_path = _os.path.abspath(media_path)
        folder = _os.path.dirname(abs_path)
        if folder not in folder_pairs:
            folder_pairs[folder] = {
                _os.path.abspath(path): pair
                for pair in _find_pairs_in_folder(folder).values()
                for path in pair
            }
        pair = folder_pairs[folder].get(abs_path)
        path_pairs[media_path] = pair
        if pair and abs_path == _os.path.abspath(pair[0]) \
                and (not primary or _needs_raw_fallback(primary)):
            raw_meta = _read_cached_or_exif(pair[1], cache_root, fetched)
            if not raw_meta and pair[1] not in needed:
                needed.append(pair[1])

    # Deduplicate and read misses in bounded exiftool batches
    misses = []
    for path in needed:
        if path not in fetched and path not in misses:
            misses.append(path)
    for i in range(0, len(misses), 50):
        chunk = misses[i:i + 50]
        batch = MetadataReader.read_logical_metadata_batch(chunk)
        for path in chunk:
            meta = batch.get(path) or {}
            fetched[path] = meta
            _cache_file_metadata(path, cache_root, meta)

    result = {}
    for media_path in file_paths:
        primary = fetched.get(media_path) or _read_cached_or_exif(media_path, cache_root, fetched)
        pair = path_pairs.get(media_path)
        if pair and _os.path.abspath(media_path) == _os.path.abspath(pair[0]):
            raw_meta = fetched.get(pair[1]) or _read_cached_or_exif(pair[1], cache_root, fetched)
            result[media_path] = merge_logical_metadata(primary, raw_meta)
        else:
            result[media_path] = primary
    return result
