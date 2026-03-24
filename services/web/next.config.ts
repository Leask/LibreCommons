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
  // @ts-ignore
  turbopack: {},
  transpilePackages: ['react-pdf', 'pdfjs-dist'],
};

export default nextConfig;
