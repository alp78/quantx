import tailwindcss from '@tailwindcss/vite';
import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

export default defineConfig({
    plugins: [
        tailwindcss(),
        // SvelteKit 3 takes its configuration here; there is no svelte.config.js.
        sveltekit({
            // A static SPA served by the FastAPI process itself. No Node runtime
            // in production: the dashboard has to survive on the same box as the
            // trading cycle without adding a second thing that can fail.
            adapter: adapter({ pages: 'build', assets: 'build', fallback: 'index.html', strict: true }),

            // The app is mounted at /app, not at the root — the root belongs to
            // the server-rendered fallback pages. Without this the build emits
            // absolute `/_app/...` asset URLs, every one of them 404s, and the
            // page renders as a blank body with no error visible anywhere but
            // the network tab.
            paths: { base: '/app' },
        }),
    ],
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
