import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The dev server proxies the same three paths Caddy proxies in production, so
// the app can use relative URLs everywhere and `npm run dev` still reaches the
// backend on :8000. Without this, dev would need VITE_API_URL set — which is
// exactly the build-time override that broke the public deployment.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/uploads': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true },
    },
  },
})
