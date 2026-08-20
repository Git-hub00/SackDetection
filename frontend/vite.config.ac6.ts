// TEMPORARY, untracked: the project's dev config with /api pointed at the SAC-68 AC6
// stack on 18700 instead of the compose stack's 8080. Deleted after the AC6 run.
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    proxy: {
      '/api': 'http://127.0.0.1:18700',
      '/stream': 'http://127.0.0.1:18700',
      '/ws': { target: 'ws://127.0.0.1:18700', ws: true },
    },
  },
})
