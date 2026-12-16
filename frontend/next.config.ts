import path from "node:path";
import type { NextConfig } from "next";

const config: NextConfig = {
  turbopack: { root: path.resolve(__dirname) },
  distDir: process.env.AEP_DIST_DIR ?? ".next", // the browser tests use their own build
  devIndicators: false,
};

export default config;
