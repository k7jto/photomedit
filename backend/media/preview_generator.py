"""Preview and thumbnail generator."""
import io
import logging
import os
import hashlib
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional, Tuple
from PIL import Image, ImageOps
import rawpy
from backend.media.pairing import RAW_EXTENSIONS

class PreviewGenerator:
    """Generate thumbnails and previews for media files."""

    RAW_EXTENSIONS = RAW_EXTENSIONS

    @classmethod
    def _load_raw_image(cls, raw_path: str, max_size: Tuple[int, int]) -> Image.Image:
        """Load a RAW image, preferring the camera's embedded JPEG preview.

        Extracting the embedded preview avoids the expensive demosaic/postprocess
        step (which can take tens of seconds on slow NAS hardware). Fall back to
        rawpy.postprocess() when no suitable embedded preview exists.
        """
        try:
            with rawpy.imread(raw_path) as raw:
                try:
                    thumb = raw.extract_thumb()
                except Exception as exc:
                    logging.debug(f"Embedded RAW preview unavailable for {raw_path}: {exc}")
                else:
                    try:
                        if thumb.format == rawpy.ThumbFormat.JPEG:
                            img = Image.open(io.BytesIO(thumb.data))
                            img = ImageOps.exif_transpose(img)
                        elif thumb.format == rawpy.ThumbFormat.BITMAP:
                            img = Image.fromarray(thumb.data)
                        else:
                            img = None
                        # Use the embedded preview only if it does not need upscaling
                        # to satisfy the requested bounding box.
                        if img is not None and min(max_size[0] / img.width,
                                                  max_size[1] / img.height) <= 1.0:
                            return img if img.mode == 'RGB' else img.convert('RGB')
                    except Exception as exc:
                        logging.debug(f"Could not decode embedded RAW preview for {raw_path}: {exc}")
        except Exception as exc:
            logging.debug(f"Could not open RAW file {raw_path}: {exc}")

        with rawpy.imread(raw_path) as raw:
            rgb = raw.postprocess(use_camera_wb=True, half_size=True)
        return Image.fromarray(rgb)

    # Class‑level structures for single‑flight deduplication
    _singleflight_lock = threading.Lock()
    _singleflight_map: dict[str, threading.Event | str] = {}

    def __init__(self, cache_root: str):
        self.cache_root = cache_root
        os.makedirs(cache_root, exist_ok=True)

    # --------------------------------------------------------------------- #
    # Helper: high‑resolution cache key
    # --------------------------------------------------------------------- #
    def _get_cache_path(self, media_path: str, size: str = 'thumb') -> str:
        """Cache key includes st_mtime_ns and file size for precise invalidation."""
        stat_info = os.stat(media_path)
        mtime_ns = stat_info.st_mtime_ns
        file_size = stat_info.st_size
        path_hash = hashlib.md5(media_path.encode()).hexdigest()
        cache_key = f"{path_hash}_{mtime_ns}_{file_size}_{size}"
        return os.path.join(self.cache_root, f"{cache_key}.jpg")

    # --------------------------------------------------------------------- #
    # Core single‑flight runner
    # --------------------------------------------------------------------- #
    @classmethod
    def _run_singleflight(cls, cache_path: str, generator_func):
        """Run generator_func once per cache_path; waiters share the result."""
        if os.path.exists(cache_path):
            return cache_path

        with cls._singleflight_lock:
            if os.path.exists(cache_path):
                return cache_path
            existing = cls._singleflight_map.get(cache_path)
            if existing is not None and isinstance(existing, threading.Event):
                ev = existing
                owner = False
            else:
                ev = threading.Event()
                cls._singleflight_map[cache_path] = ev
                owner = True

        if not owner:
            ev.wait(timeout=60)
            return cache_path if os.path.exists(cache_path) else None

        tmp_path = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            generator_func(tmp_path)
            os.replace(tmp_path, cache_path)
            return cache_path
        except Exception as exc:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            logging.error(f"Preview generation failed for {cache_path}: {exc}")
            return None
        finally:
            with cls._singleflight_lock:
                cls._singleflight_map.pop(cache_path, None)
                ev.set()

    # Public API – thumbnail / preview generation
    # --------------------------------------------------------------------- #
    def generate_image_thumbnail(self, image_path: str,
                                 max_size: Tuple[int, int] = (512, 512)) -> Optional[str]:
        """Generate a JPEG thumbnail; cache result safely."""
        cache_path = self._get_cache_path(image_path, 'thumb')

        def generator(tmp_path: str) -> None:
            """Read the source image, resize, and save as JPEG to *tmp_path*."""
            ext = Path(image_path).suffix.lower()
            if ext in self.RAW_EXTENSIONS:
                img = self._load_raw_image(image_path, max_size)
            else:
                img = Image.open(image_path)
                if img.mode in ('RGBA', 'LA', 'P'):
                    background = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode == 'P':
                        img = img.convert('RGBA')
                    background.paste(img,
                                     mask=img.split()[-1] if img.mode == 'RGBA' else None)
                    img = background
                elif img.mode != 'RGB':
                    img = img.convert('RGB')
            img.thumbnail(max_size, Image.Resampling.LANCZOS)
            img.save(tmp_path, 'JPEG', quality=85)

        return self._run_singleflight(cache_path, generator)

    def generate_video_thumbnail(self, video_path: str,
                                 max_size: Tuple[int, int] = (300, 300)) -> Optional[str]:
        """Generate a JPEG thumbnail for a video using ffmpeg; cache safely."""
        cache_path = self._get_cache_path(video_path, 'thumb')

        def generator(tmp_path: str) -> None:
            """Extract a frame from *video_path* and save a scaled JPEG to *tmp_path*."""
            probe_cmd = [
                'ffprobe', '-v', 'error', '-show_entries',
                'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1',
                video_path
            ]
            result = subprocess.run(probe_cmd, capture_output=True, text=True, timeout=10)
            duration = float(result.stdout.strip()) if result.returncode == 0 else 1.0
            seek_time = duration * 0.1

            extract_cmd = [
                'ffmpeg', '-i', video_path,
                '-ss', str(seek_time),
                '-vframes', '1',
                '-vf', f'scale={max_size[0]}:{max_size[1]}:force_original_aspect_ratio=decrease',
                '-y', tmp_path
            ]
            subprocess.run(extract_cmd, capture_output=True, timeout=30)

        return self._run_singleflight(cache_path, generator)

    def generate_preview(self, media_path: str, is_image: bool = True,
                         max_size: Tuple[int, int] = (2048, 2048)) -> Optional[str]:
        """Generate a larger preview image (or video thumbnail)."""
        cache_path = self._get_cache_path(media_path, 'preview')

        def generator(tmp_path: str) -> None:
            """Create a preview image; for videos we reuse video thumbnail logic."""
            if is_image:
                ext = Path(media_path).suffix.lower()
                if ext in self.RAW_EXTENSIONS:
                    img = self._load_raw_image(media_path, max_size)
                else:
                    img = Image.open(media_path)
                    if img.mode in ('RGBA', 'LA', 'P'):
                        background = Image.new('RGB', img.size, (255, 255, 255))
                        if img.mode == 'P':
                            img = img.convert('RGBA')
                        background.paste(img,
                                         mask=img.split()[-1] if img.mode == 'RGBA' else None)
                        img = background
                    elif img.mode != 'RGB':
                        img = img.convert('RGB')
                img.thumbnail(max_size, Image.Resampling.LANCZOS)
                img.save(tmp_path, 'JPEG', quality=90)
            else:
                # For videos we delegate to the video‑thumbnail generator
                self.generate_video_thumbnail(media_path, max_size)

        return self._run_singleflight(cache_path, generator)