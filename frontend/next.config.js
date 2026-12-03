/** @type {import('next').NextConfig} */
const isProd = process.env.NODE_ENV === "production";
const defaultBackendOrigin = isProd ? "https://api.dvttalent.com" : "http://127.0.0.1:8000";
const backendOrigin = (process.env.BACKEND_API_URL || process.env.INTERNAL_API_URL || defaultBackendOrigin)
  .replace(/\/api\/v1\/?$/, "")
  .replace(/\/$/, "");

const nextConfig = {
  output: "standalone",
  serverExternalPackages: ["axios"],
  env: {
    NEXT_PUBLIC_API_URL: process.env.NEXT_PUBLIC_API_URL || "/api/v1",
    NEXT_PUBLIC_WS_URL:
      process.env.NEXT_PUBLIC_WS_URL || (isProd ? "" : "ws://localhost:8000/api/v1/ws"),
  },
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: `${backendOrigin}/api/v1/:path*`,
      },
    ];
  },
  async headers() {
    return [
      {
        source: "/invite/:path*",
        headers: [
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "Cache-Control", value: "no-store, no-cache, must-revalidate, private" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
      {
        source: "/:path*",
        headers: [
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "SAMEORIGIN" },
        ],
      },
    ];
  },
};

module.exports = nextConfig;
