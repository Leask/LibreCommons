import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  images: {
    remotePatterns: [
      {
        protocol: 'https',
        hostname: 's3.jhuo.ca',
        port: '',
        pathname: '/testing-01/arxiv_thumbs/**',
      },
    ],
  },
};

export default nextConfig;
