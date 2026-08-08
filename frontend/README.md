# Dashboard

SvelteKit 5 + Tailwind v4 + lightweight-charts. Static SPA, served by the same
FastAPI process that serves the API — **one process, not two**. The box's actual
job is running the trading cycle; a second runtime that has to be alive for the
dashboard to work is a second thing that can be down.

```bash
npm install
npm run dev      # http://localhost:5173/app, proxies /api to :8000
npm run build    # -> build/, picked up automatically at /app
npm run check    # svelte-check; currently 0 errors, 0 warnings
```

For dev you need both halves running:

```bash
.quant/bin/python -m quant.web    # API on :8000
npm run dev                       # SPA on :5173
```

In production only the first is needed — `create_app()` mounts `build/` at
`/app` if it exists, so <http://127.0.0.1:8000/app> is the whole thing.

## Why the server-rendered pages still exist

They are the fallback. `mount_spa()` returns `False` on a clone that has never
run `npm install`, and the Jinja2 dashboard at `/` keeps working. Deleting it
would mean a fresh checkout has no dashboard until Node is installed, on a
project whose entire deployment story is "one Python process and a timer".

## Layout

```
src/
├── lib/
│   ├── api.js                  # the only module that talks to the backend
│   ├── format.js               # one definition per number shape
│   ├── theme.js                # theme persistence + CSS token reads
│   ├── types.js                # JSDoc typedefs for every API response
│   ├── styles/
│   │   ├── tokens.css          # spacing, radius, motion, chart palette
│   │   ├── global.css          # Tailwind bridge + base
│   │   └── themes/{dark,light}.css
│   └── components/
│       ├── ui/                 # Card, Stat, Badge, Tabs, EmptyState, Skeleton
│       └── charts/             # PriceChart, EquityChart, Sparkline
└── routes/
    ├── +layout.svelte          # sidebar, health poll, theme toggle
    ├── +page.svelte            # Overview
    ├── book/                   # stop distances, tightest first
    ├── inspect/                # THE page — see below
    ├── trades/                 # closed round trips, MFE/MAE
    └── system/                 # every cycle that has run
```

## The inspect page

The reason this exists. A candlestick chart with a moving average is available
anywhere; what is only computable here is the rest of it:

- the **SMA200** the symbol had to close above to be eligible at all
- the **ATR(40) stop band** its initial stop was sized from
- the **actual stop** currently in force, read from the order journal
- the **actual fills**, placed on the bar they happened on

Plus a panel that shows each entry gate against its threshold, so "the system
holds this" becomes checkable rather than trusted.

`/trades` does the same thing for the other end: every closed round trip carries
**how it ended** — `stop`, `delisted`, or `unrecorded` for an exit this system
did not decide. The distribution above the table is the diagnostic, not any
single row. It is drawn with the categorical slots rather than green/red on
purpose: an exit reason is a category, not a good or bad outcome, and colouring
it by sentiment would assert something false about `delisted`.

The indicators are computed by `quant/web/instrument.py` using the **same
functions the strategy calls**. A dashboard that reimplements RSI will
eventually disagree with the system it is explaining, and the disagreement
would be invisible.

## Colour

The chart palette in `tokens.css` is validated, not chosen. Slots 1–3 clear
adjacent CVD ΔE 9.4 and normal-vision ΔE 26.5 against the dark surface.

Green/red is used for **P&L text and candles only**, where a sign or the bar's
own geometry carries the direction too. It is deliberately *not* used to
distinguish two halves of a distribution: measured on this surface the pair
separates by ΔE 5.2 under deuteranopia, well under the 8 required. Diverging
fills use blue↔red (ΔE 19.2).

Status colours never travel alone — every `Badge` renders its own text, so
meaning survives greyscale and `forced-colors`.

## Security

Same model as the rest of the dashboard: **read-only, localhost.** There is no
POST route and no `post` helper in `api.js`; adding one should be a visible
decision, not a one-line import. The SPA route resolves paths under `build/`
only, and proves it — the process can read the order journal and `.env`, so
traversal is tested rather than assumed (`tests/test_observability.py`).

`npm audit` reports 3 low-severity advisories in `cookie` via SvelteKit. They
are in server-side cookie parsing, which a static SPA with `ssr = false` never
executes. Not force-fixed, because `--force` would move SvelteKit to a major
that has not been tested here.
