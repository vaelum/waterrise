import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { waterriseComments } from "./waterrise-vite.mjs";

const comments = waterriseComments({ item: process.env.WATERRISE_DEMO_ITEM, test: true });

export default defineConfig({
  cacheDir: process.env.WATERRISE_DEMO_CACHE || "node_modules/.vite",
  plugins: [react({ babel: comments.babel }), ...comments.plugins],
});
