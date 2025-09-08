'use client';

import { useState, useCallback } from 'react';
import Image from 'next/image';

interface PaperThumbnailsProps {
  hash: string;
  className?: string;
}

export const PaperThumbnails = ({ hash, className = '' }: PaperThumbnailsProps) => {
  const [loadedImages, setLoadedImages] = useState<Set<number>>(new Set());
  const [failedImages, setFailedImages] = useState<Set<number>>(new Set());

  const hashPrefix = hash.substring(0, 2);
  const baseUrl = `https://s3.jhuo.ca/testing-01/arxiv_thumbs/${hashPrefix}/${hash}`;

  const handleImageLoad = useCallback((index: number) => {
    setLoadedImages(prev => {
      const newSet = new Set(prev);
      newSet.add(index);
      return newSet;
    });
  }, []);

  const handleImageError = useCallback((index: number) => {
    setFailedImages(prev => {
      const newSet = new Set(prev);
      newSet.add(index);
      return newSet;
    });
  }, []);

  const visibleImages = Array.from({ length: 8 }, (_, i) => i + 1).filter(
    index => !failedImages.has(index)
  );

  if (visibleImages.length === 0 && failedImages.size > 0) {
    return null;
  }

  return (
    <div className={`flex justify-center items-center gap-2 flex-wrap ${className}`}>
      {visibleImages.map(index => {
        const paddedIndex = index.toString().padStart(2, '0');
        const imageUrl = `${baseUrl}/thumbnail_page_${paddedIndex}.jpg`;
        const isLoaded = loadedImages.has(index);
        const hasFailed = failedImages.has(index);

        if (hasFailed) return null;

        return (
          <div
            key={index}
            className={`relative overflow-hidden rounded border border-border/20 bg-muted/10 transition-opacity duration-300 ${
              isLoaded ? 'opacity-100' : 'opacity-0'
            }`}
            style={{ width: '125px', height: '167px' }}
          >
            <Image
              src={imageUrl}
              alt={`Page ${index} thumbnail`}
              fill
              className="object-cover"
              onLoad={() => handleImageLoad(index)}
              onError={() => handleImageError(index)}
              sizes="60px"
            />
          </div>
        );
      })}
    </div>
  );
};