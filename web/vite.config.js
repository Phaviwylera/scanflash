import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    allowedHosts: true,
  },
  build: {
    rolldownOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("/node_modules/ethers/")) return "ethers";
          if (id.includes("/node_modules/@noble/") || id.includes("/node_modules/aes-js/")) return "crypto-vendors";
        },
      },
    },
  },
});
