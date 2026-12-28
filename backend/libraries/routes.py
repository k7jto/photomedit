# Library and folder routes.
from flask import Blueprint, request, jsonify, current_app
from backend.config.loader import Config
from backend.libraries.filesystem import scan_folder, scan_media_files
from backend.media.metadata_reader import read_effective_logical_metadata_batch
from backend.media.pairing import pair_paths
from backend.media.metadata_cache import get_cached_metadata, set_cached_metadata
from backend.security.sanitizer import PathSanitizer
import os

# Corrections (flag for correction) - best-effort import
try:
    from backend.utils.corrections import read_corrections
except Exception:  # pragma: no cover - corrections utils always present in this repo
    read_corrections = None

libraries_bp = Blueprint('libraries', __name__)

def _apply_list_metadata(entry: dict, meta: dict) -> None:
    """Populate list-entry summary fields from parsed logical metadata."""
    entry['eventDate'] = meta.get('eventDate')
    entry['hasSubject'] = bool(meta.get('hasSubject') or meta.get('subject'))
    entry['hasNotes'] = bool(meta.get('hasNotes') or meta.get('notes'))
    entry['hasPeople'] = bool(meta.get('hasPeople') or meta.get('people'))
    entry['reviewStatus'] = meta.get('reviewStatus', 'unreviewed')

@libraries_bp.route('/libraries', methods=['GET'])
def list_libraries():
    """List all configured libraries."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    libraries = [
        {'id': lib['id'], 'name': lib.get('name', lib['id'])}
        for lib in config.libraries
    ]
    return jsonify(libraries), 200


@libraries_bp.route('/libraries/<library_id>/folders', methods=['GET'])
def list_folders(library_id: str):
    """List folders in a library."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    library = config.get_library(library_id)
    if not library:
        return jsonify({'error': 'not_found', 'message': 'Library not found'}), 404
    parent = request.args.get('parent', '')
    folders = scan_folder(library['rootPath'], parent)
    for folder in folders:
        folder['id'] = f"{library_id}|{folder['id']}"
    return jsonify(folders), 200


# New route: create folder
@libraries_bp.route('/libraries/<library_id>/folders', methods=['POST'])
def create_folder(library_id: str):
    """Create a new folder within a library."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    library = config.get_library(library_id)
    if not library:
        return jsonify({'error': 'not_found', 'message': 'Library not found'}), 404
    data = request.get_json()
    if not data or 'name' not in data:
        return jsonify({'error': 'validation_error', 'message': 'Folder name required'}), 400
    folder_name = data['name'].strip()
    if not folder_name:
        return jsonify({'error': 'validation_error', 'message': 'Folder name cannot be empty'}), 400
    # Simple sanitization - prevent path traversal
    if '..' in folder_name or folder_name.startswith('/'):
        return jsonify({'error': 'validation_error', 'message': 'Invalid folder name'}), 400
    # Create folder under library root
    full_path = os.path.join(library['rootPath'], folder_name)
    try:
        os.makedirs(full_path, exist_ok=False)
    except Exception as e:
        return jsonify({'error': 'internal_error', 'message': str(e)}), 500
    # Return created folder node
    folder_node = {
        'id': f"{library_id}|{folder_name}",
        'name': folder_name
    }
    return jsonify({'folder': folder_node}), 201


@libraries_bp.route('/libraries/<library_id>/folders/<path:folder_id>/media', methods=['GET'])
@libraries_bp.route('/libraries/<library_id>/folders/media', methods=['GET'], defaults={'folder_id': ''})
def list_media(library_id: str, folder_id: str):
    """List media files in a folder."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500
    library = config.get_library(library_id)
    if not library:
        return jsonify({'error': 'not_found', 'message': 'Library not found'}), 404
    relative_path = folder_id.replace(f"{library_id}|", "", 1) if folder_id.startswith(f"{library_id}|") else folder_id
    is_valid, resolved_path, error = PathSanitizer.sanitize_path(library['rootPath'], relative_path)
    if not is_valid:
        return jsonify({'error': 'validation_error', 'message': error}), 400

    limit = request.args.get('limit', type=int)
    offset = request.args.get('offset', type=int) or 0
    if limit is not None and limit < 0:
        limit = None
    if offset < 0:
        offset = 0
    review_status = request.args.get('reviewStatus', 'unreviewed')
    if review_status not in ['unreviewed', 'reviewed', 'all']:
        review_status = 'unreviewed'

    media_files = scan_media_files(library['rootPath'], relative_path)
    image_exts = {'.jpg', '.jpeg', '.orf', '.nef', '.cr2', '.cr3', '.raf', '.arw', '.dng', '.tif', '.tiff'}

    # Read corrections once for the folder (all listed files share it)
    corrections_by_file = {}
    if read_corrections is not None:
        try:
            corrections_by_file = read_corrections(resolved_path)
        except Exception:
            corrections_by_file = {}

    paths = [os.path.join(library['rootPath'], mf['relativePath']) for mf in media_files]
    effective = read_effective_logical_metadata_batch(paths, config.thumbnail_cache_root)

    result = []
    for mf, media_path in zip(media_files, paths):
        media_id = f"{library_id}|{mf['relativePath']}"
        entry = {
            'id': media_id,
            'filename': mf['filename'],
            'relativePath': mf['relativePath'],
            'mediaType': 'image' if mf['extension'].lower() in image_exts else 'video',
            'thumbnailUrl': f"/api/media/{media_id}/thumbnail",
            'eventDate': None,
            'hasSubject': False,
            'hasNotes': False,
            'hasPeople': False,
            'reviewStatus': 'unreviewed'
        }
        corr = None
        for pair_file in pair_paths(media_path):
            corr = corrections_by_file.get(os.path.basename(pair_file))
            if corr:
                break
        if corr:
            entry['correctionNeeded'] = True
            entry['correctionNotes'] = corr.get('correctionNotes', '')
            entry['flaggedAt'] = corr.get('flaggedAt', '')
        _apply_list_metadata(entry, effective.get(media_path) or {})
        if review_status == 'all' or entry.get('reviewStatus') == review_status:
            result.append(entry)

    if offset:
        result = result[offset:]
    if limit is not None:
        result = result[:limit]
    return jsonify(result), 200