import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "/static/chat/",
  build: {
    outDir: "../app/static/chat",
    emptyOutDir: true,
    cssCodeSplit: false,
    rollupOptions: {
      input: "src/main.jsx",
      output: {
        entryFileNames: "chat.js",
        chunkFileNames: "chat-[name].js",
        assetFileNames: (info) => info.name && info.name.endsWith(".css") ? "chat.css" : "chat-[name][extname]",
      },
    },
  },
});
