// A static SPA: no server rendering, one bundle, all routing in the browser.
// The backend is a read-only JSON API and nothing more, which is what keeps
// the deployment a single Python process.
export const ssr = false;
export const prerender = false;
