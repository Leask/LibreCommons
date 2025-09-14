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

export function ScrollableThumbnails({
  hash,
  paperTitle,
  maxThumbnails = 8
}: ScrollableThumbnailsProps) {
  const [thumbnails, setThumbnails] = useState<ThumbnailState[]>([]);
  const [hasValidThumbnails, setHasValidThumbnails] = useState<boolean | null>(null);
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const thumbnailUrls = generateThumbnailUrls(hash).slice(0, maxThumbnails);
    const initialThumbnails = thumbnailUrls.map(url => ({
      url,
      loaded: false,
      error: false,
    }));

    setThumbnails(initialThumbnails);

    // Check if the first thumbnail exists by attempting to load it
    const firstThumbnail = new window.Image();
    firstThumbnail.onload = () => {
      setHasValidThumbnails(true);
    };
    firstThumbnail.onerror = () => {
      setHasValidThumbnails(false);
    };
    firstThumbnail.src = thumbnailUrls[0];

    return () => {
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

  const handleImageLoad = (index: number) => {
    setThumbnails(prev => prev.map((thumb, i) =>
      i === index ? { ...thumb, loaded: true } : thumb
    ));
  };

  const handleImageError = (index: number) => {
    setThumbnails(prev => prev.map((thumb, i) =>
      i === index ? { ...thumb, error: true } : thumb
    ));
  };

  // Don't render anything if we've determined there are no valid thumbnails
  if (hasValidThumbnails === false) {
    console.log('🚫 ScrollableThumbnails: hasValidThumbnails is false, returning null');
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
    console.log('🚫 ScrollableThumbnails: validThumbnails.length is 0, returning null');
    return null;
  }

  return (
    <div className="my-3">
      {/* Paper Preview title */ }
      <div className="text-sm font-medium text-cyan-200 mb-2">
        Paper Preview
      </div>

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
                  className={ `object-cover transition-opacity duration-200 ${thumbnail.loaded ? 'opacity-100' : 'opacity-0'
                    }` }
                  onLoad={ () => handleImageLoad(index) }
                  onError={ () => handleImageError(index) }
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
