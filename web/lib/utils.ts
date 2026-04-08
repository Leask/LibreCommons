import { type ClassValue, clsx } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export const generateThumbnailUrls = (hash: string, count: number = 8): string[] => {
  if (!hash) return [];
  const baseUrl = `https://commons-storage.ii.inc/arxiv_thumbs/${hash.substring(0, 2)}/${hash}`;
  return Array.from({ length: count }, (_, i) => {
    const page = (i + 1).toString().padStart(2, '0');
    return `${baseUrl}/thumbnail_page_${page}.jpg`;
  });
};
