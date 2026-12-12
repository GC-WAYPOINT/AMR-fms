import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  base: '/react/',
  build: {
    rolldownOptions: {
      input: { main: 'index.html', control: 'control.html' },   // control: 관제 화면 (static/ 이전 중)
    },
  },
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        ws: true,
      },
      '/health': 'http://127.0.0.1:8000',
    },
  },
})
