import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
    base: './',
    plugins: [
        tailwindcss(),
    ],
    server: {
        watch: {
            ignored: ['!../../**/*'], // Ensure Vite watches parent folder
        }
    },
    build: {
        outDir: 'dist', // Output directory
        sourcemap: false,
        rollupOptions: {
            output: {
                entryFileNames: '[name].js',
                chunkFileNames: '[name].js',
                assetFileNames: '[name][extname]'
            }
        }
    }
})