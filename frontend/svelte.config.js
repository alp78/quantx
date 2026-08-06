import adapter from '@sveltejs/adapter-static';

/** @type {import('@sveltejs/kit').Config} */
export default {
    kit: {
        // A static SPA served by the FastAPI process itself. No Node runtime in
        // production: the dashboard has to survive on the same box as the
        // trading cycle without adding a second thing that can fail.
        adapter: adapter({ pages: 'build', assets: 'build', fallback: 'index.html', strict: true }),
    },
};
