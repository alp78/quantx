import adapter from '@sveltejs/adapter-static';

/** @type {import('@sveltejs/kit').Config} */
export default {
    kit: {
        // A static SPA served by the FastAPI process itself. No Node runtime in
        // production: the dashboard has to survive on the same box as the
        // trading cycle without adding a second thing that can fail.
        adapter: adapter({ pages: 'build', assets: 'build', fallback: 'index.html', strict: true }),

        // The app is mounted at /app, not at the root — the root belongs to the
        // server-rendered fallback pages. Without this the build emits absolute
        // `/_app/...` asset URLs, every one of them 404s, and the page renders
        // as a blank body with no error visible anywhere but the network tab.
        paths: { base: '/app' },
    },
};
