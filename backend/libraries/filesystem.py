"""Filesystem utilities for library browsing."""
import os
from pathlib import Path
from typing import List, Dict, Any, Optional
from backend.security.sanitizer import PathSanitizer
from backend.media.pairing import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, find_pairs_in_folder

# Synology/NAS system directories and files that must never be surfaced as
# library folders or media files.
NAS_SYSTEM_DIRS = {
    '.rejected',
    '@eaDir',      # Synology thumbnail cache directory
    '@Recycle',    # Synology recycle bin
    '#recycle',    # Alternative recycle bin name
    '.thumbnails', # Linux thumbnail cache
    '.Trash',      # Linux trash
    '.Trash-1000', # Linux user trash
}
NAS_SYSTEM_FILES = {
    '.DS_Store',   # macOS metadata
    'Thumbs.db',   # Windows thumbnail cache
    'desktop.ini', # Windows folder settings
}


def _is_nas_system_dir(name: str) -> bool:
    """True for Synology/NAS system directories (@*, #*, and known names)."""
    return name in NAS_SYSTEM_DIRS or name.startswith('@') or name.startswith('#')


def scan_folder(root_path: str, relative_path: str = "") -> List[Dict[str, Any]]:
    """
    Scan a folder and return folder tree nodes.
    
    Returns list of folder nodes with:
    - id: libraryId|relativePath
    - name: folder name
    - relativePath: relative path from library root
    - hasChildren: boolean
    """
    folders = []
    
    # Resolve full path
    is_valid, resolved_path, error = PathSanitizer.sanitize_path(root_path, relative_path)
    if not is_valid:
        return folders
    
    try:
        folder_path = Path(resolved_path)
        if not folder_path.exists() or not folder_path.is_dir():
            return folders
        
        # Scan directory
        for item in folder_path.iterdir():
            if not item.is_dir():
                continue
            # Skip hidden directories and NAS system directories
            if item.name.startswith('.') or _is_nas_system_dir(item.name):
                continue
            item_relative = os.path.relpath(item, root_path)

            # Check if it has children (non-hidden, non-system subdirectories)
            has_children = any(
                child.is_dir()
                and not child.name.startswith('.')
                and not _is_nas_system_dir(child.name)
                for child in item.iterdir()
            )

            folders.append({
                'id': item_relative.replace(os.sep, '/'),
                'name': item.name,
                'relativePath': item_relative.replace(os.sep, '/'),
                'hasChildren': has_children
            })
        
        # Sort by name
        folders.sort(key=lambda x: x['name'].lower())
        
    except Exception:
        pass
    
    return folders


def scan_media_files(root_path: str, relative_path: str = "") -> List[Dict[str, Any]]:
    """
    Scan a folder for media files.
    
    Returns list of media file info.
    """
    media_files = []
    
    # Resolve full path
    is_valid, resolved_path, error = PathSanitizer.sanitize_path(root_path, relative_path)
    if not is_valid:
        return media_files
    
    try:
        folder_path = Path(resolved_path)
        if not folder_path.exists() or not folder_path.is_dir():
            return media_files
        
        # Hide the RAW of an unambiguous same-basename RAW+JPG pair; the JPG
        # is the single visible item. Ambiguous stems are left untouched.
        paired_raws = {os.path.abspath(raw_path)
                       for _, raw_path in find_pairs_in_folder(resolved_path).values()}

        for item in folder_path.iterdir():
            if not item.is_file():
                continue
            # Skip hidden files and NAS system files
            if item.name.startswith('.') or item.name in NAS_SYSTEM_FILES:
                continue
            if os.path.abspath(str(item)) in paired_raws:
                continue
            ext = item.suffix.lower()
            if ext in IMAGE_EXTENSIONS or ext in VIDEO_EXTENSIONS:
                item_relative = os.path.relpath(item, root_path)
                media_files.append({
                    'path': str(item),
                    'relativePath': item_relative.replace(os.sep, '/'),
                    'filename': item.name,
                    'extension': ext
                })
        
        # Sort by filename
        media_files.sort(key=lambda x: x['filename'].lower())
        
    except Exception:
        pass
    
    return media_files

