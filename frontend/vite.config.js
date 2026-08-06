import tailwindcss from '@tailwindcss/vite';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

export default defineConfig({
    plugins: [tailwindcss(), sveltekit()],
    server: {
        // In dev the SPA runs on 5173 and the API on 8000. Proxying keeps the
        // frontend's fetches same-origin, so no CORS rule has to exist in the
        // backend — and therefore none can be left switched on in production.
        proxy: { '/api': 'http://127.0.0.1:8000', '/health': 'http://127.0.0.1:8000' },
    },
    build: {
        sourcemap: 'hidden',
        rollupOptions: {
            output: {
                manualChunks(id) {
                    if (id.includes('node_modules')) {
                        if (id.includes('lightweight-charts') || id.includes('fancy-canvas'))
                            return 'vendor-lwc';
                        if (id.includes('lucide')) return 'vendor-icons';
                    }
                },
            },
        },
    },
});
