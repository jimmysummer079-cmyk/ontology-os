import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 后端 server.py：/ -> static/index.html，/static/* -> static/*
// 故 base='/static/'，产物引用 /static/assets/... 可被直接托管。
export default defineConfig({
  plugins: [react()],
  base: '/static/',
  build: {
    outDir: '../ontology_os/static',
    emptyOutDir: true,
    assetsDir: 'assets',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
  },
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8765' },
  },
});
