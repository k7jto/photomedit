"""Detection of unambiguous same-basename RAW+JPG pairs."""
import os
from typing import Dict, Optional, Tuple

JPG_EXTENSIONS = {'.jpg', '.jpeg'}
RAW_EXTENSIONS = {'.orf', '.nef', '.cr2', '.cr3', '.raf', '.arw', '.dng'}

IMAGE_EXTENSIONS = JPG_EXTENSIONS | RAW_EXTENSIONS | {'.tif', '.tiff'}
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.m4v', '.avi', '.mkv'}

_SYSTEM_FILES = {'.DS_Store', 'Thumbs.db', 'desktop.ini'}


def find_pairs_in_folder(folder_path: str) -> Dict[str, Tuple[str, str]]:
    """Map case-insensitive stem -> (jpg_path, raw_path) for unambiguous pairs only.

    A stem is considered ambiguous (and therefore not paired) when more than one
    JPG or more than one RAW shares it in the same folder.
    """
    candidates: Dict[str, Dict[str, list]] = {}
    try:
        with os.scandir(folder_path) as entries:
            for entry in entries:
                if not entry.is_file() or entry.name.startswith(('.', '@', '#')):
                    continue
                if entry.name in _SYSTEM_FILES:
                    continue
                stem, ext = os.path.splitext(entry.name)
                ext = ext.lower()
                if ext in JPG_EXTENSIONS:
                    kind = 'jpg'
                elif ext in RAW_EXTENSIONS:
                    kind = 'raw'
                else:
                    continue
                bucket = candidates.setdefault(stem.lower(), {'jpg': [], 'raw': []})
                bucket[kind].append(entry.path)
    except OSError:
        return {}

    return {
        stem: (bucket['jpg'][0], bucket['raw'][0])
        for stem, bucket in candidates.items()
        if len(bucket['jpg']) == 1 and len(bucket['raw']) == 1
    }


def find_pair(media_path: str) -> Optional[Tuple[str, str]]:
    """Return (jpg_path, raw_path) when *media_path* belongs to an unambiguous pair."""
    target = os.path.abspath(media_path)
    for jpg_path, raw_path in find_pairs_in_folder(os.path.dirname(target)).values():
        if os.path.abspath(jpg_path) == target or os.path.abspath(raw_path) == target:
            return jpg_path, raw_path
    return None


def pair_paths(media_path: str) -> list[str]:
    """Return all file paths in the pair containing *media_path* (ordered JPG, RAW)."""
    pair = find_pair(media_path)
    if pair:
        return list(pair)
    return [media_path]
