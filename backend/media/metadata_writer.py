"""Metadata writer."""
import os
import subprocess
import tempfile
import logging
import re
from typing import Dict, Any

log = logging.getLogger(__name__)

_SAFE_TAG = re.compile(r'[A-Za-z0-9][A-Za-z0-9:_-]*')


def _parse_people(value: Any) -> list[str]:
    """Normalize the people field into a list of names."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = [str(value)]
    return [name.strip() for item in raw_items for name in item.split(',') if name.strip()]


class MetadataWriter:
    """Write logical metadata using exiftool via an argfile (CLI-injection safe)."""

    @staticmethod
    def _user_comment_holds_notes(media_path: str) -> bool:
        """Preserve legacy UserComment values that actually hold Notes."""
        try:
            from backend.media.metadata_reader import MetadataReader
            exif = MetadataReader._run_exiftool(
                media_path, ['-XMP:UserComment', '-XMP:Description', '-IPTC:Caption-Abstract']
            )
            if not exif:
                return False
            user_comment = str(exif.get('XMP:UserComment') or '').strip()
            notes = str(exif.get('XMP:Description') or exif.get('IPTC:Caption-Abstract') or '').strip()
            return bool(user_comment and notes and user_comment == notes
                        and not user_comment.startswith('PhotoMedit:'))
        except Exception:
            return False

    @staticmethod
    def _build_arg_lines(media_path: str, metadata: Dict[str, Any], is_image: bool) -> list[str]:
        """Translate logical field names into exiftool tag arguments."""
        lines: list[str] = []

        def add(tag: str, value: Any) -> None:
            if not _SAFE_TAG.fullmatch(tag):
                log.error(f"Rejected unsafe metadata tag name: {tag!r}")
                raise ValueError(f"Unsafe tag name: {tag!r}")
            str_value = str(value).replace('\n', ' ').replace('\r', ' ')
            lines.append(f'-{tag}={str_value}')

        for key, value in metadata.items():
            if value is None:
                continue
            str_value = str(value).strip()

            if key == 'subject':
                add('XMP:Title', str_value)
                if is_image:
                    add('IPTC:ObjectName', str_value)
            elif key == 'notes':
                add('XMP:Description', str_value)
                if is_image:
                    add('IPTC:Caption-Abstract', str_value)
            elif key == 'people':
                people = _parse_people(value)
                if people:
                    for person in people:
                        add('XMP:Subject', person)
                        if is_image:
                            add('IPTC:Keywords', person)
                else:
                    add('XMP:Subject', '')
                    if is_image:
                        add('IPTC:Keywords', '')
            elif key == 'locationName':
                add('XMP:Location', str_value)
                if is_image:
                    add('IPTC:Location', str_value)
            elif key == 'locationCoords':
                coords = value if isinstance(value, dict) else {}
                lat, lon = coords.get('lat'), coords.get('lon')
                if is_image and lat is not None and lon is not None:
                    add('EXIF:GPSLatitude', lat)
                    add('EXIF:GPSLongitude', lon)
                    add('EXIF:GPSLatitudeRef', 'N' if float(lat) >= 0 else 'S')
                    add('EXIF:GPSLongitudeRef', 'E' if float(lon) >= 0 else 'W')
                elif not coords and is_image:
                    for tag in ('EXIF:GPSLatitude', 'EXIF:GPSLongitude',
                                'EXIF:GPSLatitudeRef', 'EXIF:GPSLongitudeRef'):
                        add(tag, '')
            elif key == 'reviewStatus':
                if not MetadataWriter._user_comment_holds_notes(media_path):
                    add('XMP:UserComment', f'PhotoMedit:{str_value.lower()}')
            elif key == 'eventDate':
                if str_value:
                    add('XMP:DateCreated', str_value)
                    if is_image:
                        add('EXIF:DateTimeOriginal', str_value)
                else:
                    add('XMP:DateCreated', '')
            elif key in ('eventDateDisplay', 'eventDatePrecision', 'eventDateApproximate'):
                # Custom PhotoMedit XMP tags require an ExifTool user-defined tag
                # config; skip rather than emit undefined-tag warnings.
                continue
            else:
                if not _SAFE_TAG.fullmatch(key):
                    log.error(f"Rejected unsafe metadata tag name: {key!r}")
                    raise ValueError(f"Unsafe tag name: {key!r}")
                add(key, str_value)

        return lines

    @staticmethod
    def write_metadata(media_path: str, metadata: Dict[str, Any], is_image: bool) -> bool:
        """Write metadata to a file using exiftool via argfile to avoid CLI injection."""
        try:
            arg_lines = MetadataWriter._build_arg_lines(media_path, metadata, is_image)
            if not arg_lines:
                return True

            with tempfile.NamedTemporaryFile(mode='w', delete=False, encoding='utf-8') as af:
                af.write('\n'.join(arg_lines))
                argfile_path = af.name
            try:
                cmd = [
                    'exiftool',
                    '-@', argfile_path,
                    '-overwrite_original',
                    '--', media_path
                ]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                if result.returncode != 0 or 'Warning: Tag' in result.stderr:
                    log.error(f"exiftool failed for {media_path}: {result.stderr}")
                    return False
                return True
            finally:
                os.remove(argfile_path)
        except Exception as e:
            log.error(f"Failed to write metadata to {media_path}: {e}")
            return False
