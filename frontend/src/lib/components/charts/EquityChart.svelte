<!--
  EquityChart — the account over time, as an area.

  Linear, not log: a live account's history spans months and a few percent,
  and a log axis on that range says nothing a linear one does not. The
  reasoning that makes log right for a 25-year backtest curve does not
  transfer to an account that has just started.

  One series, so no legend: the card's title already says what is plotted.
  The peak is drawn as a named reference line, because the distance between
  the curve and that line *is* the drawdown the kill switch is watching.
-->
<script>
	import { onDestroy } from 'svelte';
	import { token } from '#lib/theme.js';

	/** @type {{points?: {time:string,value:number}[], height?: number, days?: number, peak?: number|null}} */
	let { points = [], height = 280, days = 0, peak = null } = $props();

	/** @type {HTMLDivElement|null} */
	let container = $state(null);
	/** @type {any} */
	let chart = null;
	/** @type {ResizeObserver|null} */
	let observer = null;
	/** @type {MutationObserver|null} */
	let themeWatch = null;

	// lightweight-charts wants strictly ascending, unique times. Two cycles on
	// one calendar day (a manual re-run) would otherwise throw; the later wins.
	let series = $derived.by(() => {
		const byDay = new Map();
		for (const p of points) byDay.set(p.time, p.value);
		return [...byDay.entries()]
			.sort((a, b) => (a[0] < b[0] ? -1 : 1))
			.map(([time, value]) => ({ time, value }));
	});

	function destroy() {
		observer?.disconnect();
		observer = null;
		chart?.remove();
		chart = null;
	}

	async function build() {
		if (!container || series.length < 2) return;
		const { createChart, AreaSeries, LineStyle } = await import('lightweight-charts');
		if (!container) return;
		destroy();
		const accent = token('--accent-primary', '#8F7BFF');
		chart = createChart(container, {
			height,
			layout: {
				background: { color: 'transparent' },
				textColor: token('--text-muted', '#7F8898'),
				fontFamily: token('--font-sans', 'system-ui'),
				fontSize: 12,
				attributionLogo: false
			},
			grid: {
				vertLines: { visible: false },
				horzLines: { color: token('--grid-line', '#1B1E26') }
			},
			localization: {
				priceFormatter: (/** @type {number} */ v) => `$${Math.round(v).toLocaleString('en-US')}`
			},
			rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.12, bottom: 0.08 } },
			timeScale: { borderVisible: false, fixLeftEdge: true, fixRightEdge: true },
			crosshair: {
				vertLine: { labelBackgroundColor: token('--surface-3', '#232733') },
				horzLine: { labelBackgroundColor: token('--surface-3', '#232733') }
			},
			handleScroll: false,
			handleScale: false
		});
		const area = chart.addSeries(AreaSeries, {
			lineColor: accent,
			topColor: `${accent}2E`,
			bottomColor: `${accent}00`,
			lineWidth: 2,
			priceLineVisible: false,
			crosshairMarkerRadius: 4,
			crosshairMarkerBorderColor: token('--surface-1', '#12141A'),
			crosshairMarkerBorderWidth: 2
		});
		area.setData(series);
		if (peak && Number.isFinite(peak)) {
			area.createPriceLine({
				price: peak,
				color: token('--text-secondary', '#A9B0BD'),
				lineWidth: 1,
				lineStyle: LineStyle.Dashed,
				axisLabelVisible: true,
				title: 'peak'
			});
		}
		const visible = days > 0 ? series.slice(-days) : series;
		chart.timeScale().setVisibleRange({
			from: visible[0].time,
			to: visible[visible.length - 1].time
		});
		observer = new ResizeObserver(() => {
			if (container) chart?.applyOptions({ width: container.clientWidth });
		});
		observer.observe(container);
	}

	$effect(() => {
		const _ = [series.length, days, peak, height];
		if (container && series.length >= 2) build();
	});

	// The chart reads its colours once, at build time, so a theme flip has to
	// rebuild it — otherwise a light page keeps a dark chart's ink.
	$effect(() => {
		if (typeof MutationObserver === 'undefined') return;
		themeWatch = new MutationObserver(() => build());
		themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
		return () => themeWatch?.disconnect();
	});

	onDestroy(destroy);
</script>

{#if series.length < 2}
	<div
		class="flex items-center justify-center text-[length:var(--text-sm)] text-muted"
		style="height:{height}px"
	>
		Two cycles are needed before there is a line to draw.
	</div>
{:else}
	<div bind:this={container} class="w-full"></div>
{/if}
