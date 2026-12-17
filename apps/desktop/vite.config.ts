import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

// Production build: dist/ is served by the FastAPI quant service on the same loopback origin.
// Dev: `npm run dev` proxies /api (including WS /api/v1/stream) to the local Python service.
export default defineConfig({
  plugins: [vue()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': { target: process.env.QUANT_DEV_TARGET || 'http://127.0.0.1:8765', changeOrigin: false, ws: true },
    },
  },
  build: { outDir: 'dist', emptyOutDir: true, target: 'es2022', sourcemap: false, chunkSizeWarningLimit: 1200 },
})