'use client';

import { useState, useEffect } from 'react';
import NextImage from 'next/image';
import { generateThumbnailUrls } from '@/lib/utils';

interface PaperThumbnailsProps {
  hash: string;
  paperTitle: string;
}

interface ThumbnailState {
  url: string;
  loaded: boolean;
  error: boolean;
}

const validThumbnailHashes = new Set<string>();

export function PaperThumbnails({ hash, paperTitle }: PaperThumbnailsProps) {
  const [thumbnails, setThumbnails] = useState<ThumbnailState[]>([]);
  const [hasValidThumbnails, setHasValidThumbnails] = useState<boolean | null>(() => (
    validThumbnailHashes.has(hash) ? true : null
  ));

  useEffect(() => {
    const thumbnailUrls = generateThumbnailUrls(hash);
    const initialThumbnails = thumbnailUrls.map(url => ({
      url,
      loaded: false,
      error: false,
    }));

    setThumbnails(initialThumbnails);

    if (validThumbnailHashes.has(hash)) {
      setHasValidThumbnails(true);
      return;
    }

    setHasValidThumbnails(null);

    // Check if any thumbnails exist by attempting to load the first one
    const firstThumbnail = new window.Image();
    firstThumbnail.onload = () => {
      validThumbnailHashes.add(hash);
      setHasValidThumbnails(true);
    };
    firstThumbnail.onerror = () => {
      setHasValidThumbnails(false);
    };
    firstThumbnail.src = thumbnailUrls[0];

    // Cleanup function to cancel image loading if component unmounts
    return () => {
      firstThumbnail.onload = null;
      firstThumbnail.onerror = null;
    };
  }, [hash]);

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
    return null;
  }

  // Show loading state while we're checking for thumbnails
  if (hasValidThumbnails === null) {
    return (
      <div className="flex justify-center py-4">
        <div className="w-4 h-4 border-2 border-muted border-t-primary rounded-full animate-spin" />
      </div>
    );
  }

  return (
    <div className="py-4 border-t border-border/20">
      <div className="flex items-center gap-2 mb-3">
        <span className="text-sm font-medium text-muted-foreground">Paper Preview</span>
        <div className="h-px flex-1 bg-border/30" />
      </div>

      <div className="flex justify-center">
        <div className="flex gap-2 flex-wrap justify-center max-w-full overflow-hidden">
          { thumbnails.map((thumbnail, index) => {
            // Don't render thumbnails that have errored (except during initial load)
            if (thumbnail.error) return null;

            return (
              <div
                key={ index }
                className="relative flex-shrink-0 w-[125px] h-[167px] bg-muted/20 rounded border border-border/30 overflow-hidden"
              >
                <NextImage
                  src={ thumbnail.url }
                  alt={ `${paperTitle} - Page ${index + 1}` }
                  fill
                  sizes="125px"
                  className={ `object-cover transition-opacity duration-200 ${thumbnail.loaded ? 'opacity-100' : 'opacity-0'
                    }` }
                  onLoad={ () => handleImageLoad(index) }
                  onError={ () => handleImageError(index) }
                  loading="lazy"
                  unoptimized
                />
                { !thumbnail.loaded && (
                  <div className="absolute inset-0 flex items-center justify-center">
                    <div className="w-3 h-3 border border-muted border-t-primary rounded-full animate-spin" />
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
