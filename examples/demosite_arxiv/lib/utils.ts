import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function generateThumbnailUrls(hash: string): string[] {
  const hashPrefix = hash.substring(0, 2);
  const baseUrl = `https://s3.jhuo.ca/testing-01/arxiv_thumbs/${hashPrefix}/${hash}`;
  
  return Array.from({ length: 8 }, (_, i) => 
    `${baseUrl}/thumbnail_page_0${(i + 1).toString().padStart(1, '0')}.jpg`
  );
}
