import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development the API runs separately; requests to /api are forwarded to it.
const apiPort = process.env.VITE_API_PORT || '8000'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': `http://localhost:${apiPort}` } },
})
