import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The Python server serves ../static: index.html at "/" and the hashed files under /assets/.
// No inline scripts, so the page runs under the server's CSP (script-src 'self').
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../static", emptyOutDir: true, modulePreload: { polyfill: false }, sourcemap: false },
});
