import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { resolve } from "path";

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      input: {
        status: resolve(__dirname, "src/status.tsx"),
        react_stream: resolve(__dirname, "src/react_stream.tsx"),
      },
      output: {
        entryFileNames: "assets/[name].js",
      },
    },
  },
  test: {
    environment: "jsdom",
  },
});