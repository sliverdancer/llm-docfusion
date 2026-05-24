import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const projectRoot = fileURLToPath(new URL('.', import.meta.url))

export default defineConfig({
    plugins: [react()],
    resolve: {
        alias: {
            // Some mirrored installs ship cssinjs without a complete `es/` bundle.
            // Point Vite at the CJS entry that is present so production builds stay stable.
            '@ant-design/cssinjs': path.resolve(projectRoot, 'node_modules/@ant-design/cssinjs/lib/index.js'),
        },
    },
    server: {
        port: 3000,
        strictPort: false,
        proxy: {
            '/api': {
                target: 'http://localhost:8000',
                changeOrigin: true,
            },
        },
    },
    build: {
        chunkSizeWarningLimit: 1500
    }
})
