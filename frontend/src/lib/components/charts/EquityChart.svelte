<!--
  EquityChart — the account over time, as an area.

  Linear, not log: this account's whole history spans one week and a few
  dollars, and a log axis on that range says nothing a linear one does not.
  The reasoning that makes log right for a 25-year backtest curve does not
  transfer to a live account that has just started.
-->
<script>
	import { onDestroy, onMount } from 'svelte';
	import { token } from '$lib/theme.js';

	/** @type {{points?: {time:string,value:number}[], height?: number}} */
	let { points = [], height = 260 } = $props();

	/** @type {HTMLDivElement|null} */
	let container = $state(null);
	/** @type {any} */
	let chart = null;
	/** @type {ResizeObserver|null} */
	let observer = null;

	async function build() {
		if (!container || points.length < 2) return;
		const { createChart, AreaSeries } = await import('lightweight-charts');
		chart?.remove();
		const accent = token('--accent-primary', '#3B82F6');
		chart = createChart(container, {
			height,
			layout: {
				background: { color: 'transparent' },
				textColor: token('--text-muted', '#5E6B80'),
				attributionLogo: false
			},
			grid: {
				vertLines: { visible: false },
				horzLines: { color: token('--grid-line', '#1A2030') }
			},
			rightPriceScale: { borderVisible: false },
			timeScale: { borderVisible: false }
		});
		const series = chart.addSeries(AreaSeries, {
			lineColor: accent,
			topColor: `${accent}33`,
			bottomColor: `${accent}00`,
			lineWidth: 2
		});
		series.setData(points);
		chart.timeScale().fitContent();
		observer = new ResizeObserver(() => {
			if (container) chart?.applyOptions({ width: container.clientWidth });
		});
		observer.observe(container);
	}

	onMount(() => {
		build();
	});
	onDestroy(() => {
		observer?.disconnect();
		chart?.remove();
	});
	$effect(() => {
		const _ = points.length;
		if (container && points.length >= 2) build();
	});
</script>

{#if points.length < 2}
	<div class="flex items-center justify-center text-[12px] text-muted" style="height:{height}px">
		Two cycles are needed before there is a line to draw.
	</div>
{:else}
	<div bind:this={container} class="w-full"></div>
{/if}
