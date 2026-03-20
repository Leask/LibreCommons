import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  //assetPrefix: '/web/',
  webpack: (config) => {
    config.resolve.alias = {
      ...(config.resolve.alias || {}),
      canvas: false,
      encoding: false,
    };
    config.resolve.fallback = {
      ...(config.resolve.fallback || {}),
      canvas: false,
      encoding: false,
    };
    return config;
  },
  // @ts-expect-error - turbopack is a valid experimental option in Next.js 16 but types might be missing
  turbopack: {},
  transpilePackages: ['react-pdf', 'pdfjs-dist'],
};

export default nextConfig;
