import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // In development the API runs on its own port; built, it serves these files itself.
  // It keeps the page's own host, since the API takes no entry from a page of another origin.
  server: {
    proxy: {
      "/signals": { target: "http://localhost:8000", changeOrigin: false },
      "/ask": { target: "http://localhost:8000", changeOrigin: false },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: "src/testing/setup.ts",
    unstubGlobals: true,
    // look.test.ts reads the styles.
    css: true,
  },
});
