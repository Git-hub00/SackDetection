import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The SPA is served by nginx in production (TDD §4); in dev these proxies make the
// same-origin paths work without CORS, so the dev and production URL shapes match
// and a path that works in one cannot silently break in the other.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://localhost:8080',
      '/stream': 'http://localhost:8080',
      '/ws': { target: 'ws://localhost:8080', ws: true },
    },
  },
  test: { environment: 'jsdom', globals: true, setupFiles: ['./src/test-setup.ts'] },
})
