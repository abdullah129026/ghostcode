/* Next.js config methods (v2 item 2, slice 2): Next.js invokes
   rewrites/redirects/headers on the exported config object, so they
   are never ghosts here. A non-framework method in the config is
   still a ghost. */

/** @type {import('next').NextConfig} */
const nextConfig = {
  async rewrites() {
    return [];
  },

  async redirects() {
    return [];
  },

  async headers() {
    return [];
  },

  helper() {
    return 1;
  },
};

module.exports = nextConfig;
