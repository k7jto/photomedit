from flask import Blueprint, request, jsonify, current_app
from pathlib import Path
import tempfile
import shutil
import os
import re
import magic   # python-magic for mime detection
import logging
from datetime import datetime
from werkzeug.utils import secure_filename
from backend.security.sanitizer import PathSanitizer
from backend.utils.file_io import create_directory_with_permissions

logger = logging.getLogger(__name__)

upload_bp = Blueprint('upload', __name__)

EXTENSION_MIME_MAP = {
    '.jpg': {'image/jpeg', 'image/jpg'},
    '.jpeg': {'image/jpeg', 'image/jpg'},
    '.png': {'image/png'},
    '.tif': {'image/tiff', 'image/x-tiff'},
    '.tiff': {'image/tiff', 'image/x-tiff'},
    '.webp': {'image/webp'},
    '.gif': {'image/gif'},
    '.mp4': {'video/mp4'},
    '.mov': {'video/quicktime', 'video/mov'},
    '.m4v': {'video/x-m4v', 'video/mp4'},
    '.avi': {'video/x-msvideo', 'video/avi'},
    '.orf': {'image/x-olympus-orf', 'image/orf', 'application/octet-stream'},
    '.nef': {'image/x-nikon-nef', 'image/nef', 'application/octet-stream'},
    '.cr2': {'image/x-canon-cr2', 'image/cr2', 'application/octet-stream'},
    '.cr3': {'image/x-canon-cr3', 'image/cr3', 'application/octet-stream'},
    '.raf': {'image/x-fujifilm-raf', 'image/raf', 'application/octet-stream'},
    '.arw': {'image/x-sony-arw', 'image/arw', 'application/octet-stream'},
    '.dng': {'image/x-adobe-dng', 'image/dng', 'image/tiff', 'application/octet-stream'},
}
ALLOWED_MIME_TYPES = set().union(*EXTENSION_MIME_MAP.values()) - {'application/octet-stream'}

@upload_bp.route('/libraries/<library_id>/upload', methods=['POST'])
def upload_files(library_id: str):
    """Upload files with streaming to avoid full memory load."""
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500

    # Get library configuration using library_id
    library = config.get_library(library_id)
    if not library:
        return jsonify({'error': 'not_found', 'message': 'Library not found'}), 404

    # Parse fields from form payload
    # New style fields: uploadName (friendly name), folder (target subfolder), batchName (legacy)
    # Fallback to legacy targetFolder for compatibility
    upload_name = request.form.get('uploadName')
    target_folder = request.form.get('folder') or request.form.get('targetFolder')
    batch_name = request.form.get('batchName')

    # Determine final destination directory
    dest_root = Path(library['rootPath'])
    # Validate that the root exists
    if not dest_root.exists():
        return jsonify({'error': 'validation_error', 'message': 'Library root path does not exist'}), 500

    # If a subfolder is specified, sanitize and resolve it
    if target_folder:
        is_valid, resolved_target, error_msg = PathSanitizer.sanitize_path(library['rootPath'], target_folder)
        if not is_valid:
            return jsonify({'error': 'validation_error', 'message': error_msg}), 400
        dest_root = Path(resolved_target)
    else:
        # No explicit folder; use the library root as destination
        pass

    # If batch_name is provided, create a subdirectory under dest_root
    if batch_name:
        dest_dir = dest_root / secure_filename(batch_name)
    else:
        dest_dir = dest_root

    # Ensure destination directory exists
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return jsonify({'error': 'internal_error', 'message': str(e)}), 500

    # Rate limiting / upload quota checks
    max_files = getattr(config, 'max_upload_files', 500)
    max_bytes_per_file = getattr(config, 'max_upload_bytes_per_file', config.max_upload_size)
    # Track how many files we have processed in this request
    uploaded_count = 0
    total_bytes = 0

    uploaded_entries = []
    error_entries = []
    temp_files = []  # track temp file paths for cleanup

    # Helper to safely close and remove temp file
    def cleanup_temp_file(temp_path):
        try:
            if temp_path and Path(temp_path).exists():
                Path(temp_path).unlink()
        except Exception as e:
            logging.error(f'Error cleaning up temp file {temp_path}: {e}')

    # Using request.files.getlist because Flask packages multi‑part form data under that key
    file_objs = request.files.getlist('files')
    if not file_objs:
        return jsonify({'error': 'validation_error', 'message': 'No files provided'}), 400

    for file_obj in file_objs:
        filename = file_obj.filename
        if not filename:
            continue

        # Sanitize filename
        sanitized_filename = secure_filename(filename)
        if not sanitized_filename:
            error_entries.append({
                'filename': filename,
                'error': 'validation_error',
                'message': 'Filename is empty or unsafe after sanitization'
            })
            continue

        # Create temporary file to stream content
        fd, temp_path = tempfile.mkstemp()
        temp_files.append(temp_path)
        try:
            with open(fd, 'wb') as tmp:
                file_obj.seek(0)
                total_read = 0
                while True:
                    chunk = file_obj.stream.read(8192)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > max_bytes_per_file:
                        raise ValueError(f'File {filename} exceeds per-file size limit of {max_bytes_per_file} bytes')
                    tmp.write(chunk)
        except Exception as e:
            logging.error(f'Error reading/writing file {filename}: {e}')
            error_entries.append({
                'filename': filename,
                'error': 'validation_error',
                'message': str(e)
            })
            cleanup_temp_file(temp_path)
            continue

        # Detect MIME type from first bytes of temp file
        try:
            with open(temp_path, 'rb') as f:
                magic_bytes = f.read(1024)
                detected_mime = magic.from_buffer(magic_bytes, mime=True)
        except Exception as e:
            logging.error(f'Mime detection failed for {filename}: {e}')
            detected_mime = 'application/octet-stream'

        # Validate MIME type and extension/MIME consistency
        ext = Path(sanitized_filename).suffix.lower()
        allowed_for_ext = EXTENSION_MIME_MAP.get(ext)
        if (detected_mime not in ALLOWED_MIME_TYPES or
                (allowed_for_ext is not None and detected_mime not in allowed_for_ext)):
            error_entries.append({
                'filename': filename,
                'error': 'unsupported_mime',
                'message': f'MIME type {detected_mime} does not match extension {ext or "(none)"}'
            })
            cleanup_temp_file(temp_path)
            continue

        # Determine final destination path, avoid overwrite
        final_path = dest_dir / sanitized_filename
        counter = 1
        while final_path.exists():
            stem = final_path.stem
            suffix = final_path.suffix
            final_path = dest_dir / f"{stem}_{counter}{suffix}"
            counter += 1
        try:
            shutil.move(temp_path, str(final_path))
        except Exception as e:
            logging.error(f'Failed to move {temp_path} to {final_path}: {e}')
            error_entries.append({
                'filename': filename,
                'error': 'internal_error',
                'message': f'Failed to move file: {e}'
            })
            cleanup_temp_file(temp_path)
            continue

        # Build response entry
        rel_path = final_path.relative_to(Path(library['rootPath']))
        media_id = f"{library_id}|{rel_path.as_posix()}"
        uploaded_entries.append({
            'filename': sanitized_filename,
            'relativePath': rel_path.as_posix(),
            'mediaId': media_id
        })
        logging.info(f'Successfully uploaded {filename} as {media_id}')
        uploaded_count += 1
        total_bytes += final_path.stat().st_size

        # Enforce global upload count limit
        if uploaded_count > max_files:
            error_entries.append({
                'filename': filename,
                'error': 'validation_error',
                'message': f'Uploaded file count exceeds limit of {max_files}'
            })
            # Optionally roll back or just continue marking errors
            continue

        # Enforce total upload size limit if configured
        max_total_bytes = getattr(config, 'max_upload_bytes_total', 20 * 1024 * 1024 * 1024)  # 20 GB default
        if total_bytes > max_total_bytes:
            error_entries.append({
                'filename': filename,
                'error': 'validation_error',
                'message': f'Total uploaded size exceeds limit of {max_total_bytes} bytes'
            })
            continue

    # End for each file

    return jsonify({
        'uploaded': uploaded_entries,
        'errors': error_entries
    }), 200


def sanitize_upload_name(name: str) -> str:
    """Sanitize upload name for use as a directory name."""
    sanitized = name.lower()
    sanitized = sanitized.replace(' ', '-')
    sanitized = re.sub(r'[^a-z0-9_-]', '', sanitized)
    sanitized = sanitized.strip('-_')
    if len(sanitized) > 100:
        sanitized = sanitized[:100]
    if not sanitized:
        sanitized = 'upload'
    return sanitized


def get_unique_filename(directory: str, filename: str) -> str:
    """Get a unique filename in a directory, appending a numeric suffix on conflict."""
    if not os.path.exists(directory):
        raise ValueError(f"Directory does not exist: {directory}")
    if not os.path.isdir(directory):
        raise ValueError(f"Path is not a directory: {directory}")

    base_path = os.path.join(directory, filename)
    if not os.path.exists(base_path):
        return filename

    name, ext = os.path.splitext(filename)
    counter = 1
    while True:
        new_filename = f"{name}-{counter}{ext}"
        new_path = os.path.join(directory, new_filename)
        if not os.path.exists(new_path):
            return new_filename
        counter += 1
        if counter > 10000:
            raise ValueError("Too many filename conflicts")


def validate_file_type_binary(file_content: bytes) -> tuple:
    """Validate file type using magic bytes (binary signature).

    Returns (True, 'image'|'video') for supported types, else (False, None).
    """
    if len(file_content) < 4:
        return False, None

    try:
        mime = magic.Magic(mime=True)
        file_type = mime.from_buffer(file_content[:8192])
    except Exception as e:
        logging.error(f"Magic detection failed: {e}")
        return False, None

    image_types = {
        'image/jpeg', 'image/jpg', 'image/tiff', 'image/x-tiff',
        'image/x-canon-cr2', 'image/x-canon-cr3', 'image/x-olympus-orf',
        'image/x-nikon-nef', 'image/x-fuji-raf', 'image/x-sony-arw',
        'image/x-adobe-dng', 'image/x-panasonic-rw2',
    }
    video_types = {
        'video/mp4', 'video/quicktime', 'video/x-m4v',
    }

    if file_type in image_types:
        return True, 'image'
    elif file_type in video_types:
        return True, 'video'
    else:
        return False, None


@upload_bp.route('/upload', methods=['POST'])
def upload_standalone():
    """Standalone batch upload.

    Accepts multipart form fields: uploadName (required), optional libraryId,
    optional folder, and `files`. When libraryId is given, files are uploaded
    into that library (root or folder); otherwise they are uploaded to
    config.upload_root under a batch directory named
    {sanitized uploadName}-{timestamp}.
    """
    config = current_app.config.get('PHOTOMEDIT_CONFIG')
    if not config:
        return jsonify({'error': 'internal_error', 'message': 'Configuration not available'}), 500

    upload_name = request.form.get('uploadName', '').strip()
    library_id = request.form.get('libraryId', '').strip()
    folder = request.form.get('folder', '').strip()

    logger.info(f"Standalone upload: uploadName={upload_name}, libraryId={library_id}, folder={folder}")

    # Determine target directory
    library = None
    target_root = None
    batch_path = None
    batch_dir_name = None

    if library_id:
        library = config.get_library(library_id)
        if not library:
            return jsonify({'error': 'not_found', 'message': f'Library not found: {library_id}'}), 404

        if folder:
            # Upload directly to the specified library folder
            is_valid, resolved_path, error = PathSanitizer.sanitize_path(library['rootPath'], folder)
            if not is_valid:
                return jsonify({'error': 'validation_error', 'message': error}), 400
            if not os.path.exists(resolved_path):
                if not create_directory_with_permissions(resolved_path):
                    return jsonify({'error': 'internal_error', 'message': 'Failed to create target folder'}), 500
            elif not os.path.isdir(resolved_path):
                return jsonify({'error': 'validation_error', 'message': 'Target path exists but is not a directory'}), 400
            batch_path = resolved_path
            target_root = library['rootPath']
        else:
            # Upload to library root: create a folder named after the upload
            if not upload_name:
                return jsonify({'error': 'validation_error',
                                'message': 'Upload name is required to create a folder in the library root'}), 400
            if len(upload_name) > 100:
                return jsonify({'error': 'validation_error', 'message': 'uploadName too long (max 100 characters)'}), 400
            sanitized_name = sanitize_upload_name(upload_name)
            new_folder_path = os.path.join(library['rootPath'], sanitized_name)
            if not create_directory_with_permissions(new_folder_path):
                return jsonify({'error': 'internal_error', 'message': 'Failed to create folder'}), 500
            batch_path = new_folder_path
            target_root = library['rootPath']
    else:
        # Default: upload to uploadRoot with batch naming (standalone upload page)
        if not upload_name:
            return jsonify({'error': 'validation_error', 'message': 'uploadName is required'}), 400
        if len(upload_name) > 100:
            return jsonify({'error': 'validation_error', 'message': 'uploadName too long (max 100 characters)'}), 400

        sanitized_name = sanitize_upload_name(upload_name)
        timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        batch_dir_name = f"{sanitized_name}-{timestamp}"
        batch_path = os.path.join(config.upload_root, batch_dir_name)
        target_root = config.upload_root

        if not create_directory_with_permissions(batch_path):
            return jsonify({'error': 'internal_error', 'message': 'Failed to create upload directory'}), 500

    if not os.path.exists(batch_path) or not os.path.isdir(batch_path):
        return jsonify({'error': 'internal_error', 'message': 'Upload directory is not available'}), 500

    if 'files' not in request.files:
        return jsonify({'error': 'validation_error', 'message': 'No files provided'}), 400
    files = request.files.getlist('files')
    if not files:
        return jsonify({'error': 'validation_error', 'message': 'No files provided'}), 400

    if len(files) > config.max_upload_files:
        return jsonify({
            'error': 'validation_error',
            'message': f'Too many files (max {config.max_upload_files})'
        }), 400

    uploaded_files = []
    errors = []
    total_size = 0

    for file in files:
        if not file.filename:
            continue
        original_name = file.filename

        # Per-file and total size limits
        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)

        if file_size > config.max_upload_bytes_per_file:
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'FILE_TOO_LARGE',
                'errorMessage': f'File exceeds maximum size ({config.max_upload_bytes_per_file / (1024 * 1024):.0f} MB)',
            })
            continue
        if total_size + file_size > config.max_upload_bytes_total:
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'TOTAL_SIZE_EXCEEDED',
                'errorMessage': 'Total upload size would exceed limit',
            })
            continue

        # Binary file-type validation from magic bytes
        peek_content = file.read(8192)
        file.seek(0)
        is_valid, _media_type = validate_file_type_binary(peek_content)
        if not is_valid:
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'UNSUPPORTED_TYPE',
                'errorMessage': 'File type not supported (must be image or video)',
            })
            continue

        sanitized_filename = PathSanitizer.sanitize_filename(original_name)
        if not sanitized_filename:
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'INVALID_FILENAME',
                'errorMessage': 'Invalid filename',
            })
            continue

        try:
            unique_filename = get_unique_filename(batch_path, sanitized_filename)
        except Exception as e:
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'FILENAME_CONFLICT',
                'errorMessage': f'Failed to resolve filename conflict: {str(e)}',
            })
            continue

        temp_filename = f"{unique_filename}.tmp"
        temp_path = os.path.join(batch_path, temp_filename)
        final_path = os.path.join(batch_path, unique_filename)
        try:
            with open(temp_path, 'wb') as f:
                shutil.copyfileobj(file, f)
            if os.path.getsize(temp_path) != file_size:
                os.remove(temp_path)
                errors.append({
                    'originalName': original_name,
                    'status': 'error',
                    'errorCode': 'WRITE_FAILED',
                    'errorMessage': 'File size mismatch after write',
                })
                continue
            os.rename(temp_path, final_path)
        except Exception as e:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            errors.append({
                'originalName': original_name,
                'status': 'error',
                'errorCode': 'WRITE_FAILED',
                'errorMessage': f'Failed to save file: {str(e)}',
            })
            continue

        relative_path = os.path.relpath(final_path, target_root).replace(os.sep, '/')
        uploaded_files.append({
            'originalName': original_name,
            'storedName': unique_filename,
            'relativePath': relative_path,
            'sizeBytes': file_size,
            'status': 'ok',
        })
        total_size += file_size

    if library_id:
        if folder:
            response = {
                'uploadId': f"{library_id}|{folder}",
                'uploadName': upload_name or 'Direct upload',
                'targetDirectory': folder,
                'libraryId': library_id,
                'files': uploaded_files + errors,
            }
        else:
            folder_name = sanitize_upload_name(upload_name)
            response = {
                'uploadId': f"{library_id}|{folder_name}",
                'uploadName': upload_name,
                'targetDirectory': folder_name,
                'targetPath': os.path.join(library['rootPath'], folder_name),
                'libraryId': library_id,
                'files': uploaded_files + errors,
            }
    else:
        response = {
            'uploadId': batch_dir_name,
            'uploadName': upload_name,
            'targetDirectory': batch_dir_name,
            'files': uploaded_files + errors,
        }

    return jsonify(response), 200