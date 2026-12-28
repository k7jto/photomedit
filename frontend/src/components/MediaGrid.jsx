import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { getMedia, getThumbnailUrl, downloadMedia } from '../services/api';
import { useMediaCache } from '../contexts/MediaCacheContext';

const PAGE_SIZE = 100;

function MediaGrid() {
  const navigate = useNavigate();
  const { libraryId, folderId } = useParams();
  const { getCachedMedia, setCachedMedia } = useMediaCache();

  // Pagination / loading state
  const [media, setMedia] = useState([]);
  const [loadedCount, setLoadedCount] = useState(0);
  const [hasMore, setHasMore] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);      // appending next page
  const [initialLoading, setInitialLoading] = useState(true);  // first page for current location
  const [reviewStatus, setReviewStatus] = useState('unreviewed');

  // Guards against stale/out-of-order responses and stale observer callbacks
  const latestRequestId = useRef(0);
  const locationKeyRef = useRef('');
  const mediaRef = useRef([]);
  const sentinelRef = useRef(null);

  const getFolder = useCallback(() => {
    return folderId ? folderId.replace(`${libraryId}|`, '') : '';
  }, [folderId, libraryId]);

  const getLocationKey = useCallback((libId, folder, status) => {
    return `${libId}|${folder || ''}|${status}`;
  }, []);

  useEffect(() => {
    mediaRef.current = media;
  }, [media]);

  // Stable ref so cache updates don't retrigger the location effect (which would cause flashing).
  const getCachedMediaRef = useRef(getCachedMedia);
  useEffect(() => { getCachedMediaRef.current = getCachedMedia; }, [getCachedMedia]);
  const loadMediaRef = useRef(null);

  // Load a page of media items. When `background` is true this is a cache refresh
  // and must not toggle initialLoading/loadingMore or replace visible content on error.
  const loadMedia = useCallback(async ({ background = false } = {}) => {
    if (!libraryId) return;
    const requestId = ++latestRequestId.current;
    const folder = getFolder();
    const locationKey = getLocationKey(libraryId, folder, reviewStatus);
    locationKeyRef.current = locationKey;

    try {
      const response = await getMedia(libraryId, folder, reviewStatus, PAGE_SIZE, 0);
      const newItems = Array.isArray(response.data) ? response.data : [];
      // Ignore stale responses (fast navigation / superseded refresh)
      if (requestId !== latestRequestId.current) return;
      if (locationKeyRef.current !== locationKey) return;

      setMedia(newItems);
      mediaRef.current = newItems;
      setLoadedCount(newItems.length);
      setHasMore(newItems.length === PAGE_SIZE);
      setCachedMedia(libraryId, folder, reviewStatus, newItems);
      if (!background && requestId === latestRequestId.current) {
        setInitialLoading(false);
      }
    } catch (err) {
      if (!background && requestId === latestRequestId.current) {
        console.error('Failed to load media:', err);
        setMedia([]);
        mediaRef.current = [];
        setLoadedCount(0);
        setHasMore(false);
        setInitialLoading(false);
      }
    } finally {
      // Background cache refreshes never toggle initialLoading (no flash).
    }
  }, [libraryId, reviewStatus, getFolder, getLocationKey, setCachedMedia]);

  loadMediaRef.current = loadMedia;

  // Reset pagination whenever navigation parameters change
  useEffect(() => {
    const folder = getFolder();
    const locationKey = getLocationKey(libraryId, folder, reviewStatus);
    locationKeyRef.current = locationKey;
    latestRequestId.current += 1; // invalidate in-flight responses

    setLoadedCount(0);
    setHasMore(false);
    setLoadingMore(false);

    const cached = getCachedMediaRef.current(libraryId, folder, reviewStatus);
    if (cached && Array.isArray(cached)) {
      // Seed from cache (e.g. navigating back from MediaDetail) without flashing a loader.
      setMedia(cached);
      mediaRef.current = cached;
      setLoadedCount(cached.length);
      setHasMore(cached.length > 0 && cached.length % PAGE_SIZE === 0);
      setInitialLoading(false);
      // Background refresh to sync with server — content already visible, no flash.
      loadMediaRef.current?.({ background: true });
    } else {
      setMedia([]);
      mediaRef.current = [];
      setInitialLoading(true);
      loadMediaRef.current?.({ background: false });
    }
  }, [libraryId, folderId, reviewStatus, getFolder, getLocationKey]);

  // Load more handler (button or sentinel) — appends the next page
  const handleLoadMore = useCallback(async () => {
    if (!libraryId || !hasMore || loadingMore || initialLoading) return;
    const folder = getFolder();
    const locationKey = getLocationKey(libraryId, folder, reviewStatus);
    if (locationKeyRef.current !== locationKey) return;

    const offset = mediaRef.current.length;
    setLoadingMore(true);
    try {
      const response = await getMedia(libraryId, folder, reviewStatus, PAGE_SIZE, offset);
      const newItems = Array.isArray(response.data) ? response.data : [];
      // Bail if navigation/filter changed while request was in flight
      if (locationKeyRef.current !== locationKey) return;

      setMedia(prev => [...prev, ...newItems]);
      const merged = [...mediaRef.current, ...newItems];
      mediaRef.current = merged;
      setCachedMedia(libraryId, folder, reviewStatus, merged);
      setLoadedCount(prev => prev + newItems.length);
      setHasMore(newItems.length === PAGE_SIZE);
    } catch (err) {
      if (locationKeyRef.current === locationKey) {
        console.error('Failed to load more media:', err);
      }
    } finally {
      if (locationKeyRef.current === locationKey) {
        setLoadingMore(false);
      }
    }
  }, [libraryId, hasMore, loadingMore, initialLoading, reviewStatus, getFolder, getLocationKey, setCachedMedia]);

  const handleMediaClick = (mediaId) => {
    navigate(`/media/${encodeURIComponent(mediaId)}`);
  };

  const handleDownload = async (scope) => {
    if (!libraryId) return;

    try {
      const folder = getFolder();
      const response = await downloadMedia(libraryId, scope, folder);

      // Create blob URL and trigger download
      const blob = new Blob([response.data], { type: 'application/zip' });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `download-${scope}-${Date.now()}.zip`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (err) {
      alert(err.response?.data?.message || 'Download failed');
    }
  };

  // Render loader or "Load more" button when appropriate
  const renderBottomBar = () => {
    if (initialLoading) return null;
    if (media.length === 0) return null;
    if (loadingMore) {
      return <div style={{ textAlign: 'center', padding: '1rem' }}>Loading more...</div>;
    }
    if (!hasMore) return null;
    return (
      <div style={{ textAlign: 'center', padding: '1rem' }}>
        <button
          onClick={handleLoadMore}
          disabled={loadingMore || !hasMore}
          style={{
            padding: '0.5rem 1rem',
            fontSize: '1rem',
            cursor: loadingMore ? 'not-allowed' : 'pointer'
          }}
        >
          Load more
        </button>
      </div>
    );
  };

  // Infinite scroll sentinel. Depends on handleLoadMore so it never uses a stale closure.
  useEffect(() => {
    const sentinel = sentinelRef.current;
    if (!sentinel) return;
    if (initialLoading || loadingMore || !hasMore || media.length === 0) return;

    const observer = new IntersectionObserver(
      entries => {
        if (entries[0].isIntersecting) {
          handleLoadMore();
        }
      },
      { rootMargin: '200px', threshold: 0 }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [handleLoadMore, initialLoading, loadingMore, hasMore, media.length]);

  return (
    <div className="pm-content">
      <div className="pm-toolbar">
        <div className="pm-toolbar-left">
          <div className="pm-filter-group">
            <div className="pm-filter-label">Review Status</div>
            <div className="pm-pill-group">
              <span
                className={`pm-pill ${reviewStatus === 'unreviewed' ? 'pm-pill-active' : ''}`}
                onClick={() => setReviewStatus('unreviewed')}
                style={{ cursor: 'pointer' }}
              >
                Unreviewed
              </span>
              <span
                className={`pm-pill ${reviewStatus === 'reviewed' ? 'pm-pill-active' : ''}`}
                onClick={() => setReviewStatus('reviewed')}
                style={{ cursor: 'pointer' }}
              >
                Reviewed
              </span>
              <span
                className={`pm-pill ${reviewStatus === 'all' ? 'pm-pill-active' : ''}`}
                onClick={() => setReviewStatus('all')}
                style={{ cursor: 'pointer' }}
              >
                All
              </span>
            </div>
          </div>
        </div>
        <div className="pm-toolbar-right">
          <button
            className="pm-button pm-button-ghost"
            onClick={() => handleDownload('all')}
            style={{ marginRight: '0.5rem' }}
          >
            Download All
          </button>
          <button
            className="pm-button pm-button-ghost"
            onClick={() => handleDownload('reviewed')}
          >
            Download Reviewed
          </button>
        </div>
      </div>

      <div className="pm-media-grid-wrap">
        <div className="pm-media-grid">
          {media.map(item => (
            <div
              key={item.id}
              className="pm-media-card"
              onClick={() => handleMediaClick(item.id)}
            >
              <img
                src={getThumbnailUrl(item.id)}
                alt={item.filename}
                className="pm-media-thumb"
                loading="lazy"
                decoding="async"
                onError={(e) => {
                  e.target.style.display = 'none';
                  e.target.nextSibling.style.display = 'flex';
                }}
              />
              <div
                className="media-placeholder"
                style={{
                  display: 'none',
                  width: '100%',
                  aspectRatio: 'auto',
                  alignItems: 'center',
                  justifyContent: 'center',
                  background: 'var(--pm-surface)',
                  color: 'var(--pm-text-muted)',
                  minHeight: '120px'
                }}
              >
                No thumbnail
              </div>
              {item.mediaType === 'video' && (
                <div className="pm-media-type-badge">VIDEO</div>
              )}
              {item.reviewStatus === 'reviewed' && (
                <div className="pm-media-status-badge reviewed">✓</div>
              )}
              <div className="pm-media-meta">
                <div className="pm-media-title">{item.filename}</div>
                <div className="pm-media-subline">
                  {item.hasSubject && 'Subject '}
                  {item.hasPeople && 'People '}
                  {item.hasNotes && 'Notes'}
                </div>
              </div>
            </div>
          ))}

          {initialLoading && (
            <div
              style={{
                textAlign: 'center',
                padding: '3rem',
                color: 'var(--pm-text-muted)'
              }}
            >
              Loading...
            </div>
          )}

          {!initialLoading && media.length === 0 && (
            <div
              style={{
                textAlign: 'center',
                padding: '3rem',
                color: 'var(--pm-text-muted)'
              }}
            >
              No media files found
            </div>
          )}
        </div>

        {/* Bottom bar with Load More button */}
        {renderBottomBar()}

        {/* Sentinel element for IntersectionObserver */}
        <div ref={sentinelRef} style={{ height: '1px' }} />

      </div>
    </div>
  );
}

export default MediaGrid;
