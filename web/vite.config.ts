import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // In development the API runs on its own port; built, it serves these files itself.
  server: { proxy: { "/signals": "http://localhost:8000" } },
  test: {
    environment: "jsdom",
    setupFiles: "src/testing/setup.ts",
    unstubGlobals: true,
    // look.test.ts reads the styles.
    css: true,
  },
});
