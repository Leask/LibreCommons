import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  output: 'standalone',
  turbopack: {
    resolveAlias: {
      canvas: './lib/empty-shim.ts',
      encoding: './lib/empty-shim.ts',
    },
  },
  transpilePackages: ['react-pdf', 'pdfjs-dist'],
};

export default nextConfig;
