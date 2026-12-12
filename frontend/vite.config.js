import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development, requests to /api/* are forwarded to the FastAPI backend,
// so the browser sees one origin and no CORS setup is needed.
const BACKEND_URL = process.env.BACKEND_URL || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: BACKEND_URL,
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
});
