import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendDir = path.dirname(fileURLToPath(import.meta.url));
const backendEnv = path.resolve(frontendDir, '../backend/.env');
const simulatorApiKey = fs.existsSync(backendEnv)
  ? (fs.readFileSync(backendEnv, 'utf8').match(/^\s*SIMULATOR_API_KEY\s*=\s*(.*?)\s*$/m)?.[1] || '').replace(/^['\"]|['\"]$/g, '')
  : '';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8002',
        changeOrigin: false,
        configure(proxy) {
          proxy.on('proxyReq', (proxyReq) => {
            if (simulatorApiKey) proxyReq.setHeader('X-API-Key', simulatorApiKey);
          });
        },
      },
    },
  },
});
