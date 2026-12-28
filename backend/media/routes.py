"""Media routes."""
from flask import Blueprint, request, jsonify, send_file, current_app
from backend.config.loader import Config
from backend.media.metadata_reader import MetadataReader
from backend.media.preview_generator import PreviewGenerator

from backend.media.metadata_cache import set_cached_metadata
from backend.media.navigation import MediaNavigator
from backend.security.sanitizer import PathSanitizer
from backend.validation.schemas import MediaUpdateRequest, NavigateQuery
from backend.media.metadata_writer import MetadataWriter, _parse_people
from backend.media.pairing import IMAGE_EXTENSIONS, pair_paths
from pydantic import ValidationError
import os
from datetime import datetime, timezone
import hashlib
from backend.utils.geocoding import GeocodingService

# Corrections (flag for correction) - best-effort import
try:
    from backend.utils.corrections import (
        get_correction, read_corrections, add_correction, clear_correction,
        set_corrections_for_files, clear_corrections_for_files,
    )
except Exception:  # pragma: no cover - corrections utils always present in this repo
    get_correction = read_corrections = add_correction = clear_correction = None

media_bp = Blueprint('media', __name__)

def _parse_media_id(media_id: str) -> tuple:
    """Parse media ID into library_id and relative_path."""
    if '|' not in media_id:
        return None, None
    parts = media_id.split('|', 1)
    return parts[0], parts[1]

def _get_media_path(library_id: str, relative_path: str) -> tuple:
    """Get full media path and validate."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return None, None, {'error': 'internal_error', 'message': 'Configuration not available'}, 500
    library = config.get_library(library_id)
    if not library:
        return None, None, {'error': 'not_found', 'message': 'Library not found'}, 404
    is_valid, resolved_path, error = PathSanitizer.sanitize_path(library['rootPath'], relative_path)
    if not is_valid:
        return None, None, {'error': 'validation_error', 'message': error}, 400
    if not os.path.exists(resolved_path) or not os.path.isfile(resolved_path):
        return None, None, {'error': 'not_found', 'message': 'Media file not found'}, 404
    return resolved_path, library, None, None

@media_bp.route('/media/<path:media_id>', methods=['GET'])
def get_media(media_id: str):
    """Get media detail."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    ext = os.path.splitext(media_path)[1].lower()
    image_exts = {'.jpg', '.jpeg', '.orf', '.nef', '.cr2', '.cr3', '.raf', '.arw', '.dng', '.tif', '.tiff'}
    is_image = ext in image_exts
    src_stat = os.stat(media_path)
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    from backend.media.metadata_reader import read_effective_logical_metadata
    logical_metadata = read_effective_logical_metadata(media_path, config.thumbnail_cache_root)
    technical_metadata = MetadataReader.read_technical_metadata(media_path)
    preview_url = None
    if is_image:
        # Return preview URL; generation happens on /preview request (or prefetch).
        # Avoid blocking detail response on RAW/video conversion.
        preview_url = f"/api/media/{media_id}/preview"
    # Get correction info ("flag for correction") if corrections utils exist
    correction_info = None
    corr = None
    if get_correction is not None:
        try:
            for pair_file in pair_paths(media_path):
                corr = get_correction(os.path.dirname(media_path), os.path.basename(pair_file))
                if corr:
                    break
        except Exception:
            corr = None
    if corr:
        correction_info = {
            'active': True,
            'username': corr.get('username'),
            'notes': corr.get('correctionNotes'),
        }

    # Get publish info if publishing utils exist
    publish_info = None
    try:
        from backend.utils.publishing import get_publish_info
        for pair_file in pair_paths(media_path):
            pub = get_publish_info(os.path.dirname(media_path), os.path.basename(pair_file))
            if pub:
                publish_info = {'published': True, **pub}
                break
    except Exception:
        pass

    response_data = {
        'libraryId': library_id,
        'relativePath': relative_path,
        'filename': os.path.basename(media_path),
        'mediaType': 'image' if is_image else 'video',
        'logicalMetadata': logical_metadata,
        'technicalMetadata': technical_metadata,
        'previewUrl': preview_url,
        'downloadUrl': f"/api/media/{media_id}/download",
    }
    if correction_info:
        response_data['correction'] = correction_info
        # Flattened correction fields for clients that read them at the
        # top level of the media response.
        response_data['correctionNeeded'] = True
        response_data['correctionNotes'] = corr.get('correctionNotes', '')
        response_data['flaggedAt'] = corr.get('flaggedAt', '')
    if publish_info:
        response_data['publish'] = publish_info
    return jsonify(response_data), 200

@media_bp.route('/media/<path:media_id>/preview', methods=['GET'])
def get_preview(media_id: str):
    """Get preview image or video."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    ext = os.path.splitext(media_path)[1].lower()
    image_exts = {'.jpg', '.jpeg', '.orf', '.nef', '.cr2', '.cr3', '.raf', '.arw', '.dng', '.tif', '.tiff'}
    is_image = ext in image_exts
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    preview_gen = PreviewGenerator(config.thumbnail_cache_root)
    preview_path = preview_gen.generate_preview(media_path, is_image)
    if not preview_path or not os.path.exists(preview_path):
        return jsonify({'error': 'internal_error', 'message': 'Failed to generate preview'}), 500
    # Compute ETag based on source file stat and derivative size
    src_stat = os.stat(media_path)
    deriv_stat = os.stat(preview_path)
    etag_str = f"{src_stat.st_mtime_ns}:{src_stat.st_size}:{deriv_stat.st_size}:preview"
    etag_hash = hashlib.md5(etag_str.encode()).hexdigest()
    etag = etag_hash
    resp = send_file(preview_path, mimetype='image/jpeg', conditional=True, last_modified=datetime.fromtimestamp(src_stat.st_mtime, tz=timezone.utc), etag=etag)
    resp.headers['Cache-Control'] = 'private, max-age=86400, must-revalidate'
    return resp

@media_bp.route('/media/<path:media_id>/thumbnail', methods=['GET'])
def get_thumbnail(media_id: str):
    """Get thumbnail image."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    ext = os.path.splitext(media_path)[1].lower()
    image_exts = {'.jpg', '.jpeg', '.orf', '.nef', '.cr2', '.cr3', '.raf', '.arw', '.dng', '.tif', '.tiff'}
    is_image = ext in image_exts
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    preview_gen = PreviewGenerator(config.thumbnail_cache_root)
    if is_image:
        thumb_path = preview_gen.generate_image_thumbnail(media_path, (512, 512))
    else:
        thumb_path = preview_gen.generate_video_thumbnail(media_path, (512, 512))
    if not thumb_path or not os.path.exists(thumb_path):
        return jsonify({'error': 'internal_error', 'message': 'Failed to generate thumbnail'}), 500
    # Compute ETag based on source file stat and derivative size
    src_stat = os.stat(media_path)
    deriv_stat = os.stat(thumb_path)
    etag_str = f"{src_stat.st_mtime_ns}:{src_stat.st_size}:{deriv_stat.st_size}:thumb"
    etag_hash = hashlib.md5(etag_str.encode()).hexdigest()
    etag = etag_hash
    resp = send_file(thumb_path, mimetype='image/jpeg', conditional=True, last_modified=datetime.fromtimestamp(src_stat.st_mtime, tz=timezone.utc), etag=etag)
    resp.headers['Cache-Control'] = 'private, max-age=86400, must-revalidate'
    return resp

@media_bp.route('/media/<path:media_id>/download', methods=['GET'])
def download_media(media_id: str):
    """Download original media file."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    return send_file(media_path, as_attachment=True)

def _dates_match(actual: str, requested: str) -> bool:
    """Compare date values loosely (exiftool may normalize separators/format)."""
    a = ''.join(ch for ch in str(actual or '') if ch.isdigit())
    r = ''.join(ch for ch in str(requested or '') if ch.isdigit())
    return bool(r) and a.startswith(r[:8]) and len(a) >= len(r[:8])


def _verify_written_metadata(actual: dict, requested: dict) -> bool:
    """Confirm every requested logical field was persisted as expected."""
    for key, value in requested.items():
        if key in ('eventDateDisplay', 'eventDatePrecision', 'eventDateApproximate',
                   'correctionNeeded', 'correctionNotes', 'markReviewed'):
            continue
        if key == 'subject':
            if (actual.get('subject') or '') != (value or ''):
                return False
        elif key == 'notes':
            if (actual.get('notes') or '') != (value or ''):
                return False
        elif key == 'people':
            expected = set(_parse_people(value))
            if set(actual.get('people') or []) != expected:
                return False
        elif key == 'locationName':
            if (actual.get('locationName') or '') != (value or ''):
                return False
        elif key == 'reviewStatus':
            if (actual.get('reviewStatus') or 'unreviewed') != str(value).lower():
                return False
        elif key == 'eventDate':
            if str(value).strip() and not _dates_match(actual.get('eventDate'), value):
                return False
        elif key == 'locationCoords':
            if isinstance(value, dict) and value.get('lat') is not None and value.get('lon') is not None:
                coords = actual.get('locationCoords') or {}
                try:
                    if (abs(float(coords.get('lat')) - float(value['lat'])) > 1e-4 or
                            abs(float(coords.get('lon')) - float(value['lon'])) > 1e-4):
                        return False
                except (TypeError, ValueError):
                    return False
    return True


@media_bp.route('/media/<path:media_id>', methods=['PATCH'])
def update_media(media_id: str):
    """Update media metadata, keeping an unambiguous RAW+JPG pair in sync."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    body = request.get_json() or {}
    try:
        update_data = MediaUpdateRequest(**body)
    except ValidationError as e:
        return jsonify({'error': 'validation_error', 'message': str(e)}), 400

    # Every path in the pair receives the same metadata (JPG, RAW if paired)
    paths = pair_paths(media_path)
    filenames = [os.path.basename(p) for p in paths]
    folder_path = os.path.dirname(media_path)
    ext = os.path.splitext(media_path)[1].lower()
    is_image = ext in IMAGE_EXTENSIONS
    metadata = update_data.model_dump(exclude_none=True)

    # Correction flags live in corrections.csv; mirror them across the pair.
    if set_corrections_for_files is not None and clear_corrections_for_files is not None:
        if 'correctionNeeded' in metadata:
            correction_needed = metadata.pop('correctionNeeded')
            correction_notes = metadata.pop('correctionNotes', '') if 'correctionNotes' in metadata else ''
            username = getattr(request, 'current_user', 'unknown')
            ok = (set_corrections_for_files(folder_path, filenames, username, correction_notes)
                  if correction_needed else clear_corrections_for_files(folder_path, filenames))
            if not ok:
                return jsonify({'error': 'correction_write_failed',
                                'message': 'Failed to save correction flag'}), 500
        elif 'correctionNotes' in metadata:
            correction_notes = metadata.pop('correctionNotes')
            username = getattr(request, 'current_user', 'unknown')
            if not set_corrections_for_files(folder_path, filenames, username, correction_notes):
                return jsonify({'error': 'correction_write_failed',
                                'message': 'Failed to save correction flag'}), 500

    if body.get('markReviewed', False):
        metadata['reviewStatus'] = 'reviewed'
    if 'locationName' in metadata and 'locationCoords' not in metadata:
        config = current_app.config.get('PHOTOMEDIT_CONFIG')
        coords = GeocodingService(config).geocode(metadata['locationName'])
        if coords:
            metadata['locationCoords'] = coords

    if metadata:
        # Snapshot previous values for best-effort rollback on partial failure
        previous = {}
        for pair_file in paths:
            try:
                previous[pair_file] = MetadataReader.read_logical_metadata(pair_file)
            except Exception:
                previous[pair_file] = {}

        succeeded = []
        failed = []
        for pair_file in paths:
            pair_is_image = os.path.splitext(pair_file)[1].lower() in IMAGE_EXTENSIONS
            if MetadataWriter.write_metadata(pair_file, metadata, pair_is_image):
                succeeded.append(pair_file)
            else:
                failed.append(pair_file)

        # Verify each write actually produced the requested values
        for pair_file in list(succeeded):
            try:
                actual = MetadataReader.read_logical_metadata(pair_file)
            except Exception:
                actual = {}
            if not _verify_written_metadata(actual, metadata):
                succeeded.remove(pair_file)
                failed.append(pair_file)

        if failed:
            for pair_file in succeeded:
                pair_is_image = os.path.splitext(pair_file)[1].lower() in IMAGE_EXTENSIONS
                MetadataWriter.write_metadata(pair_file, previous[pair_file], pair_is_image)
            return jsonify({
                'error': 'metadata_write_failed',
                'message': 'Failed to write metadata to all paired files',
                'failedFiles': [os.path.basename(f) for f in failed],
            }), 500

    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    for pair_file in paths:
        try:
            src_stat = os.stat(pair_file)
            logical = MetadataReader.read_logical_metadata(pair_file)
            set_cached_metadata(
                config.thumbnail_cache_root,
                pair_file,
                src_stat.st_mtime_ns,
                src_stat.st_size,
                logical,
            )
        except Exception:
            pass
    return jsonify({'message': 'Metadata updated successfully'}), 200


@media_bp.route('/media/<path:media_id>/reject', methods=['POST'])
def reject_media(media_id: str):
    """Move media file (and its paired sibling) to the rejected folder."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    try:
        import shutil
        from pathlib import Path
        root_path = Path(library['rootPath'])
        rejected_folder = root_path / '.rejected'
        rejected_folder.mkdir(exist_ok=True)
        moved = []
        for pair_file in pair_paths(media_path):
            source_path = Path(pair_file)
            parent_folder = source_path.parent.name if source_path.parent != root_path else ''
            if parent_folder:
                dest_folder = rejected_folder / parent_folder
                dest_folder.mkdir(exist_ok=True)
                dest_path = dest_folder / source_path.name
            else:
                dest_path = rejected_folder / source_path.name
            shutil.move(str(source_path), str(dest_path))
            moved.append((source_path, dest_path))
            sidecar_path = source_path.with_suffix(source_path.suffix + '.xmp')
            if sidecar_path.exists():
                dest_sidecar = dest_path.with_suffix(dest_path.suffix + '.xmp')
                shutil.move(str(sidecar_path), str(dest_sidecar))
        return jsonify({'message': 'Media file moved to rejected folder'}), 200
    except Exception as e:
        import logging
        logging.error(f"Failed to reject media: {e}")
        # Best-effort rollback of already-moved files
        for source_path, dest_path in locals().get('moved', []):
            try:
                shutil.move(str(dest_path), str(source_path))
            except Exception:
                pass
        return jsonify({'error': 'internal_error', 'message': f'Failed to move file: {str(e)}'}), 500

@media_bp.route('/media/<path:media_id>/navigate', methods=['GET'])
def navigate_media(media_id: str):
    """Navigate to next/previous media."""
    library_id, relative_path = _parse_media_id(media_id)
    if not library_id or not relative_path:
        return jsonify({'error': 'validation_error', 'message': 'Invalid media ID format'}), 400
    media_path, library, error_dict, status = _get_media_path(library_id, relative_path)
    if error_dict:
        return jsonify(error_dict), status
    try:
        query = NavigateQuery(**request.args)
    except ValidationError as e:
        return jsonify({'error': 'validation_error', 'message': str(e)}), 400
    next_relative_path = MediaNavigator.find_next_previous(
        library['rootPath'],
        relative_path,
        query.direction,
        query.reviewStatus
    )
    next_id = None
    if next_relative_path:
        next_id = f"{library_id}|{next_relative_path}"
    return jsonify({
        'currentId': media_id,
        'direction': query.direction,
        'nextId': next_id
    }), 200