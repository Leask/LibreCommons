/** @type {import('next').NextConfig} */
const nextConfig = {
  output: 'standalone',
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
  transpilePackages: ['react-pdf', 'pdfjs-dist'],
};

export default nextConfig;
