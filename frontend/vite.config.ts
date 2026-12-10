import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend (python -m nsad_control) listens on 127.0.0.1:8765.  In development the
// Vite server proxies the API and the observation WebSocket to it; in the built demo
// the backend serves frontend/dist itself, so the page and the API share one origin.
const backend = process.env.NSAD_CONTROL_BACKEND ?? "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": backend,
      "/ws": { target: backend.replace(/^http/, "ws"), ws: true },
    },
  },
  build: { chunkSizeWarningLimit: 1500 },
});
