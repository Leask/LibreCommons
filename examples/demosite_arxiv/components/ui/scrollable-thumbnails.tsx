'use client';

import { useState, useRef, useEffect } from 'react';
import NextImage from 'next/image';
import { generateThumbnailUrls } from '@/lib/utils';
import { ChevronLeft, ChevronRight } from 'lucide-react';

interface ScrollableThumbnailsProps {
  hash: string;
  paperTitle: string;
  maxThumbnails?: number;
}

interface ThumbnailState {
  url: string;
  loaded: boolean;
  error: boolean;
}

const thumbnailLoadedCache = new Map<string, boolean>();
const validThumbnailHashes = new Set<string>();

export function ScrollableThumbnails({
  hash,
  paperTitle,
  maxThumbnails = 8
}: ScrollableThumbnailsProps) {
  const [thumbnails, setThumbnails] = useState<ThumbnailState[]>([]);
  const [hasValidThumbnails, setHasValidThumbnails] = useState<boolean | null>(() => (
    validThumbnailHashes.has(hash) ? true : null
  ));
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const thumbnailUrls = generateThumbnailUrls(hash, maxThumbnails);
    if (thumbnailUrls.length === 0) {
      setThumbnails([]);
      setHasValidThumbnails(false);
      return;
    }

    const initialThumbnails = thumbnailUrls.map(url => ({
      url,
      loaded: thumbnailLoadedCache.get(url) ?? false,
      error: false,
    }));

    setThumbnails(initialThumbnails);

    if (validThumbnailHashes.has(hash)) {
      setHasValidThumbnails(true);
      return;
    }

    setHasValidThumbnails(null);

    let cancelled = false;
    // Check if the first thumbnail exists by attempting to load it
    const firstThumbnail = new window.Image();
    firstThumbnail.onload = () => {
      if (cancelled) {
        return;
      }
      validThumbnailHashes.add(hash);
      setHasValidThumbnails(true);
    };
    firstThumbnail.onerror = () => {
      if (cancelled) {
        return;
      }
      setHasValidThumbnails(false);
    };
    firstThumbnail.src = thumbnailUrls[0];

    return () => {
      cancelled = true;
      firstThumbnail.onload = null;
      firstThumbnail.onerror = null;
    };
  }, [hash, maxThumbnails]);

  useEffect(() => {
    const checkScrollButtons = () => {
      if (scrollContainerRef.current) {
        const { scrollLeft, scrollWidth, clientWidth } = scrollContainerRef.current;
        setCanScrollLeft(scrollLeft > 0);
        setCanScrollRight(scrollLeft < scrollWidth - clientWidth - 1);
      }
    };

    checkScrollButtons();
    const container = scrollContainerRef.current;
    if (container) {
      container.addEventListener('scroll', checkScrollButtons);
      return () => container.removeEventListener('scroll', checkScrollButtons);
    }
  }, [thumbnails]);

  const scroll = (direction: 'left' | 'right') => {
    if (scrollContainerRef.current) {
      const scrollAmount = 150; // 每次滾動的距離
      const currentScroll = scrollContainerRef.current.scrollLeft;
      const newScroll = direction === 'left'
        ? currentScroll - scrollAmount
        : currentScroll + scrollAmount;

      scrollContainerRef.current.scrollTo({
        left: newScroll,
        behavior: 'smooth'
      });
    }
  };

  const handleImageLoad = (url: string) => {
    thumbnailLoadedCache.set(url, true);
    setThumbnails(prev => prev.map(thumb =>
      thumb.url === url ? { ...thumb, loaded: true, error: false } : thumb
    ));
  };

  const handleImageError = (url: string) => {
    thumbnailLoadedCache.delete(url);
    setThumbnails(prev => prev.map(thumb =>
      thumb.url === url ? { ...thumb, error: true } : thumb
    ));
  };

  // Don't render anything if we've determined there are no valid thumbnails
  if (hasValidThumbnails === false) {
    return null;
  }

  // Show loading state while we're checking for thumbnails
  if (hasValidThumbnails === null) {
    return (
      <div className="flex justify-center py-2">
        <div className="w-3 h-3 border border-cyan-400 border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }

  // Filter out only the thumbnails that have errors (failed to load)
  const validThumbnails = thumbnails.filter(thumb => !thumb.error);

  // If all thumbnails have errors, don't render anything
  if (validThumbnails.length === 0) {
    return null;
  }

  return (
    <div className="my-2">
      {/* Thumbnails container */ }
      <div className="relative">
        {/* Left scroll button */ }
        { canScrollLeft && (
          <button
            onClick={ () => scroll('left') }
            className="absolute left-0 top-1/2 -translate-y-1/2 z-10 bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-300 rounded-full p-1.5 backdrop-blur-sm border border-cyan-400/30 transition-all duration-200"
          >
            <ChevronLeft className="w-4 h-4" />
          </button>
        ) }

        {/* Right scroll button */ }
        { canScrollRight && (
          <button
            onClick={ () => scroll('right') }
            className="absolute right-0 top-1/2 -translate-y-1/2 z-10 bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-300 rounded-full p-1.5 backdrop-blur-sm border border-cyan-400/30 transition-all duration-200"
          >
            <ChevronRight className="w-4 h-4" />
          </button>
        ) }

        {/* Thumbnails grid */ }
        <div
          ref={ scrollContainerRef }
          className="flex gap-2 overflow-x-auto scrollbar-hide"
          style={ { scrollbarWidth: 'none', msOverflowStyle: 'none' } }
        >
          { thumbnails.map((thumbnail, index) => {
            // Skip thumbnails that have errors
            if (thumbnail.error) {
              return null;
            }

            return (
              <div
                key={ index }
                className="relative flex-shrink-0 w-[80px] h-[106px] bg-cyan-900/20 rounded border border-cyan-400/30 overflow-hidden hover:border-cyan-400/50 transition-colors duration-200"
              >
                <NextImage
                  src={ thumbnail.url }
                  alt={ `${paperTitle} - Page ${index + 1}` }
                  fill
                  sizes="80px"
                  className={ `object-cover transition-opacity duration-200 !m-0 !mt-0 ${thumbnail.loaded ? 'opacity-100' : 'opacity-0'
                    }` }
                  style={ { margin: 0, marginTop: 0 } }
                  onLoad={ () => handleImageLoad(thumbnail.url) }
                  onError={ () => handleImageError(thumbnail.url) }
                  loading="lazy"
                  unoptimized
                />
                { !thumbnail.loaded && (
                  <div className="absolute inset-0 flex items-center justify-center">
                    <div className="w-2 h-2 border border-cyan-400 border-t-transparent rounded-full animate-spin" />
                  </div>
                ) }
              </div>
            );
          }) }
        </div>
      </div>
    </div>
  );
}
