import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The page calls /ask and /configs; in development Vite forwards them to the Python API.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/ask": "http://localhost:8000",
      "/configs": "http://localhost:8000",
    },
  },
});
