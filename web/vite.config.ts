import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Khi phát triển (npm run dev), chuyển /api và /health sang FastAPI ở cổng 8000.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
  build: { outDir: "dist", emptyOutDir: true },
});
