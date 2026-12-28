# Dashboard

SvelteKit 3 (Svelte 5) + Tailwind v4 + lightweight-charts. Static SPA, served by the same FastAPI process that serves the API: **one process, not two**. The box's actual job is running the trading cycle; a second runtime that has to be alive for the dashboard to work is a second thing that can be down.

```bash
npm install
npm run dev      # http://localhost:5173/app, proxies /api to :8000
npm run build    # -> build/, picked up automatically at /app
npm run check    # svelte-check; 0 errors, 0 warnings, and CI keeps it there
```

For dev you need both halves running. `--demo` gives the API something to say on a machine with no account and no data:

```bash
.venv/bin/quantx demo           # API on :8000, synthetic data
npm run dev                             # SPA on :5173
```

In production only the first is needed: `create_app()` mounts `build/` at `/app` if it exists, so <http://127.0.0.1:8000/app> is the whole thing.

## Why the server-rendered pages still exist

They are the fallback. `mount_spa()` returns `False` on a clone that has never run `npm install`, and the Jinja2 dashboard at `/` keeps working. Deleting it would mean a fresh checkout has no dashboard until Node is installed, on a project whose entire deployment story is "one Python process and a timer". They also carry the research pages (saved runs, comparisons), which the SPA links to rather than rebuilds.

## Layout

```
src/
├── lib/
│   ├── api.js                  # the only module that talks to the backend
│   ├── format.js               # one definition per number shape
│   ├── sort.svelte.js          # column sorting: blanks last, numbers as numbers
│   ├── theme.js                # theme persistence + CSS token reads
│   ├── types.js                # JSDoc typedefs for every API response
│   ├── styles/
│   │   ├── tokens.css          # spacing, radius, type scale, chart palette
│   │   ├── global.css          # Tailwind bridge, base, the one table style
│   │   └── themes/{dark,light}.css
│   └── components/
│       ├── brand/              # Logo
│       ├── ui/                 # Card, Stat, Badge, Meter, StopRoom,
│       │                       # SegmentedBar, Tabs, Th, EmptyState, Skeleton
│       └── charts/             # PriceChart, EquityChart, Histogram, Sparkline
└── routes/
    ├── +layout.svelte          # sidebar, tab bar on a phone, health poll, theme
    ├── +page.svelte            # Overview: does the account need you
    ├── book/                   # what is held, and how close each stop is
    ├── inspect/                # the main page, described below
    ├── trades/                 # closed round trips and how they ended
    ├── execution/              # planned price against realised fill
    └── system/                 # every cycle, and why candidates fell away
```

## One question per page

Each page is built around a single question, and the top bar says which. The order of things on a page follows from that: the figure that answers the question first, the distribution behind it next, the full table last. A table is always there: a chart is a faster way to read the record, never the only way.

Overview leads with **one** hero number, the account's equity, and puts the kill switch beside it as a meter: drawdown from the peak against the three levels where the system reduces, halts and flattens. That pair is the answer to "does the account need you" before anything is scrolled.

## The inspect page

The reason this exists. A candlestick chart with a moving average is available anywhere; what is only computable here is the rest of it:

- the **SMA200** the symbol had to close above to be eligible at all
- the **ATR(40) stop band** its initial stop was sized from
- the **actual stop** currently in force, read from the order journal
- the **actual fills**, placed on the bar they happened on

Plus a panel that shows each entry gate against its threshold, so "the system holds this" becomes checkable rather than trusted.

The indicators are computed by `quantx/web/instrument.py` using the **same functions the strategy calls**. A dashboard that reimplements RSI will eventually disagree with the system it is explaining, and the disagreement would be invisible.

## Type

Geist and Geist Mono, bundled through fontsource rather than fetched: the page is served from localhost on a box whose sandbox denies the network, and a dashboard that waits on a font CDN renders late or not at all.

Nothing that carries information is set below 12px, and the muted text colour clears 4.5:1 on the card in both themes. Identifiers such as tickers and cycle ids are mono, so two of them in a column can be compared character by character. Large standalone figures use proportional numerals; only columns are tabular.

## Colour

Three jobs, three sets of colours, and they do not borrow from each other.

**Brand**

One accent, an iris violet, used for chrome only: navigation, focus, the equity line, the tail of the mark. It is never a data series and never a status, so it cannot be mistaken for either.

**Data**

The chart palette in `tokens.css` is validated, not chosen. Slots 1–3 pass the palette checker on both card surfaces: worst adjacent pair ΔE 9.4 under colour-vision deficiency and 26.5 in normal vision on dark, 9.4 and 27.3 on light, all clearing 3:1 contrast. A colour belongs to the *thing*, not to its rank: `stop` is blue on the trades page whether it is the commonest exit or the rarest.

Green/red is used for **P&L text and candles only**, where a sign or the bar's own geometry carries the direction too. It is deliberately *not* used to distinguish two halves of a distribution: measured on this surface the pair separates by ΔE 5.2 under deuteranopia, well under the 8 required. Diverging fills use blue↔red (ΔE 19.2).

**Status**

A status colour never travels alone: every `Badge` renders its own text, so meaning survives greyscale and `forced-colors`.

## Security

Same model as the rest of the dashboard: read-only, on localhost. There is no POST route and no `post` helper in `api.js`; adding one should be a visible decision, not a one-line import. The SPA route resolves paths under `build/` only, and proves it. The process can read the order journal and `.env`, so traversal is tested rather than assumed (`tests/test_observability.py`).

`npm audit` reports nothing. The advisories it used to carry were all against SvelteKit 2 and are gone with the move to SvelteKit 3.

## SvelteKit 3

Three things changed with the upgrade, and all three are visible in the code.

**Configuration in `vite.config.js`**

- The options are passed to the `sveltekit(...)` plugin.
- There is no `svelte.config.js`.
**The `#lib/...` alias**

- It replaces `$lib/...` and is a standard Node subpath import, declared under `imports` in `package.json`.

**Links built with `resolve()`**

- The function comes from `$app/paths`, and the active page is read from the route id.
- Nothing in the app knows it is mounted under `/app` except the one line of configuration that says so.
