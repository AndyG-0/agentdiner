import react from "@vitejs/plugin-react";
import {defineConfig} from "vitest/config";

// `npm run dev` passes API calls on to a running dashboard. Its Host and Origin checks want its own address.
const dashboard = process.env.DASHBOARD ?? "http://127.0.0.1:8080";

export default defineConfig({
  base: "./",
  plugins: [react()],
  build: {
    outDir: "../bin/dashboard-ui/dist",
    emptyOutDir: true,
    assetsInlineLimit: 0, // the page's CSP allows no inline fonts, scripts or styles
    modulePreload: {polyfill: false},
  },
  server: {proxy: {"/api": {target: dashboard, changeOrigin: true, headers: {origin: dashboard}}}},
  test: {environment: "jsdom", setupFiles: "src/test/setup.ts", restoreMocks: true},
});
