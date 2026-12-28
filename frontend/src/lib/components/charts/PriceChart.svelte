<!--
  ═══════════════════════════════════════════════════════════════════════════
   PriceChart — OHLC candles with the system's own reasoning drawn on them
  ═══════════════════════════════════════════════════════════════════════════
   This is the chart the dashboard exists for. Anyone can plot a candlestick
   with a moving average. What is only computable here is the rest of it:

     • the 200-day trend line the symbol had to close above to be eligible
     • the ATR(40) band the initial stop was sized from
     • the ACTUAL stop currently in force, from the order journal
     • the ACTUAL fills, placed on the bar they happened on

   Put together, the chart stops being a price history and becomes an
   explanation: why this was bought, what has to happen for it to be sold, and
   how much room is left.

   lightweight-charts is lazy-loaded in onMount so it stays out of the initial
   bundle — the overview page does not need a charting library to render.
  ═══════════════════════════════════════════════════════════════════════════
-->
<script>
	import { onDestroy, onMount } from 'svelte';
	import { token } from '#lib/theme.js';
	import { money, ticker } from '#lib/format.js';

	let {
		/** @type {{bars: any[], indicators: Record<string, any[]>, markers: any[], position: any, stats: any, symbol: string}|null} */
		data = null,
		height = 420,
		showTrend = true,
		showStopBand = false,
		showVolume = true
	} = $props();

	/** @type {HTMLDivElement|null} */
	let container = $state(null);
	/** @type {HTMLDivElement|null} */
	let legend = $state(null);
	/** @type {any} */
	let chart = null;
	/** @type {Record<string, any>} */
	let series = {};
	/** @type {ResizeObserver|null} */
	let resizeObserver = null;
	/** @type {any} */
	let lib = null;
	/** @type {any} */
	let hovered = $state(null);
	let failed = $state('');

	/** Colours are read from the CSS tokens rather than duplicated here, so a
	 *  theme change moves the chart and the page together. */
	function palette() {
		return {
			up: token('--candle-up', '#26A69A'),
			down: token('--candle-down', '#EF5350'),
			trend: token('--series-2', '#D95926'),
			band: token('--series-3', '#199E70'),
			stop: token('--color-negative', '#F0596A'),
			entry: token('--color-positive', '#10B981'),
			grid: token('--grid-line', '#1B1E26'),
			text: token('--text-muted', '#7F8898'),
			surface: token('--surface-1', '#12141A'),
			cross: token('--surface-3', '#232733')
		};
	}

	async function build() {
		if (!container || !data?.bars?.length) return;
		const c = palette();

		if (!lib) {
			lib = await import('lightweight-charts');
		}
		const { createChart, CandlestickSeries, LineSeries, HistogramSeries, CrosshairMode, LineStyle } =
			lib;

		destroy();
		chart = createChart(container, {
			height,
			layout: {
				background: { color: 'transparent' },
				textColor: c.text,
				fontFamily: getComputedStyle(document.documentElement).getPropertyValue('--font-sans'),
				fontSize: 12,
				attributionLogo: false
			},
			// Horizontal rules only: price is read against them, and a vertical grid
			// on a daily chart is ink that answers no question.
			grid: { vertLines: { visible: false }, horzLines: { color: c.grid } },
			rightPriceScale: { borderColor: c.grid, scaleMargins: { top: 0.08, bottom: showVolume ? 0.26 : 0.08 } },
			timeScale: { borderColor: c.grid, rightOffset: 4 },
			crosshair: {
				mode: CrosshairMode.Normal,
				vertLine: { labelBackgroundColor: c.cross },
				horzLine: { labelBackgroundColor: c.cross }
			},
			handleScroll: true,
			handleScale: true
		});

		series.candles = chart.addSeries(CandlestickSeries, {
			upColor: c.up,
			downColor: c.down,
			borderUpColor: c.up,
			borderDownColor: c.down,
			wickUpColor: c.up,
			wickDownColor: c.down,
			// The last close is already in the header. A full-width line for it
			// would compete with the two lines that are the point: stop and entry.
			priceLineVisible: false
		});
		series.candles.setData(data.bars);

		if (showVolume) {
			series.volume = chart.addSeries(HistogramSeries, {
				priceFormat: { type: 'volume' },
				priceScaleId: 'vol',
				color: c.grid,
				priceLineVisible: false,
				lastValueVisible: false
			});
			// Pinned to the bottom quarter: volume is context, not the subject,
			// and giving it its own scale keeps it from squashing the price.
			chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
			series.volume.setData(
				data.bars.map((/** @type {any} */ b) => ({
					time: b.time,
					value: b.volume,
					color: b.close >= b.open ? `${c.up}44` : `${c.down}44`
				}))
			);
		}

		if (showTrend && data.indicators?.sma200?.length) {
			series.trend = chart.addSeries(LineSeries, {
				color: c.trend,
				lineWidth: 2,
				priceLineVisible: false,
				lastValueVisible: false
			});
			series.trend.setData(data.indicators.sma200);
		}

		if (showStopBand && data.indicators?.atr_stop_band?.length) {
			series.band = chart.addSeries(LineSeries, {
				color: c.band,
				lineWidth: 1,
				lineStyle: LineStyle.Dotted,
				priceLineVisible: false,
				lastValueVisible: false
			});
			series.band.setData(data.indicators.atr_stop_band);
		}

		// The live stop, as a horizontal line on the price scale. Not a series:
		// it is one number that applies to every bar from here forward, and
		// drawing it as a flat series would imply it had that value in the past.
		if (data.position?.stop) {
			series.candles.createPriceLine({
				price: data.position.stop,
				color: c.stop,
				lineWidth: 1,
				lineStyle: LineStyle.Dashed,
				axisLabelVisible: true,
				title: 'stop'
			});
		}
		if (data.position?.entry_price) {
			series.candles.createPriceLine({
				price: data.position.entry_price,
				color: c.entry,
				lineWidth: 1,
				lineStyle: LineStyle.Dotted,
				axisLabelVisible: true,
				title: 'entry'
			});
		}

		if (data.markers?.length) {
			const marks = data.markers.map((/** @type {any} */ m) => ({
				time: m.time,
				position: m.side === 'buy' ? 'belowBar' : 'aboveBar',
				color: m.side === 'buy' ? c.entry : c.stop,
				shape: m.side === 'buy' ? 'arrowUp' : 'arrowDown',
				// Text as well as shape and colour: three channels, so the
				// marker survives greyscale and colour-vision deficiency.
				text: `${m.side.toUpperCase()} ${money(m.price)}`
			}));
			// v5 moved markers off the series object.
			if (lib.createSeriesMarkers) lib.createSeriesMarkers(series.candles, marks);
			else if (series.candles.setMarkers) series.candles.setMarkers(marks);
		}

		chart.subscribeCrosshairMove((/** @type {any} */ param) => {
			if (!param?.time || !param.seriesData?.get(series.candles)) {
				hovered = null;
				return;
			}
			const bar = param.seriesData.get(series.candles);
			hovered = { time: param.time, ...bar };
		});

		chart.timeScale().fitContent();

		resizeObserver = new ResizeObserver(() => {
			if (chart && container) chart.applyOptions({ width: container.clientWidth });
		});
		resizeObserver.observe(container);
	}

	function destroy() {
		resizeObserver?.disconnect();
		resizeObserver = null;
		chart?.remove();
		chart = null;
		series = {};
	}

	onMount(() => {
		build().catch((error) => {
			// A chart that fails silently looks like a symbol with no data.
			failed = error?.message ?? 'chart failed to load';
		});
	});

	onDestroy(destroy);

	// The chart reads its colours once, at build time, so a theme flip has to
	// rebuild it — otherwise a light page keeps a dark chart's ink.
	$effect(() => {
		if (typeof MutationObserver === 'undefined') return;
		const watch = new MutationObserver(() => {
			build().catch(() => {});
		});
		watch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
		return () => watch.disconnect();
	});

	// Rebuild when the symbol or the toggles change. Cheap enough at this data
	// size, and far less error-prone than diffing series in place.
	$effect(() => {
		const _ = [data?.symbol, data?.bars?.length, showTrend, showStopBand, showVolume, height];
		if (container && data?.bars?.length) {
			build().catch((error) => {
				failed = error?.message ?? 'chart failed to load';
			});
		}
	});

	let last = $derived(hovered ?? (data?.bars?.length ? data.bars[data.bars.length - 1] : null));
</script>

<div class="relative w-full">
	{#if failed}
		<div class="flex items-center justify-center text-[length:var(--text-sm)] text-negative" style="height:{height}px">
			{failed}
		</div>
	{:else if !data?.bars?.length}
		<div class="flex items-center justify-center text-[length:var(--text-sm)] text-muted" style="height:{height}px">
			No stored bars for this symbol.
		</div>
	{:else}
		<div
			bind:this={legend}
			class="pointer-events-none absolute left-3 top-2 z-10 flex flex-wrap items-baseline gap-x-3
				gap-y-0.5 text-[length:var(--text-xs)] tnum"
		>
			<span class="mono font-semibold text-primary">{ticker(data.symbol)}</span>
			{#if last}
				<span class="text-muted">O <span class="text-secondary">{money(last.open)}</span></span>
				<span class="text-muted">H <span class="text-secondary">{money(last.high)}</span></span>
				<span class="text-muted">L <span class="text-secondary">{money(last.low)}</span></span>
				<span class="text-muted">C <span class="text-primary">{money(last.close)}</span></span>
			{/if}
			{#if showTrend}
				<span class="flex items-center gap-1 text-muted">
					<i class="inline-block h-0.5 w-3 rounded" style="background: var(--series-2)"></i>
					SMA 200
				</span>
			{/if}
			{#if showStopBand}
				<span class="flex items-center gap-1 text-muted">
					<i class="inline-block h-0.5 w-3 rounded" style="background: var(--series-3)"></i>
					ATR stop band
				</span>
			{/if}
		</div>
		<div bind:this={container} class="w-full"></div>
	{/if}
</div>
