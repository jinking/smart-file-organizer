import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Build output is served by the local FastAPI server from the same origin.
export default defineConfig({
  plugins: [react()],
  base: "/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
  },
});
