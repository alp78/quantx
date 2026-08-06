<!-- Sparkline — a shape, not a chart. No axes, no labels; the number beside it
     carries the value and this carries the direction. -->
<script>
	/** @type {{points?: number[], width?: number, height?: number, tone?: string, class?: string}} */
	let { points = [], width = 96, height = 24, tone = 'auto', class: className = '' } = $props();

	let path = $derived.by(() => {
		const vs = points.map(Number).filter(Number.isFinite);
		if (vs.length < 2) return '';
		const lo = Math.min(...vs);
		const hi = Math.max(...vs);
		const span = hi - lo || 1;
		return vs
			.map((v, i) => {
				const x = (i / (vs.length - 1)) * width;
				const y = height - ((v - lo) / span) * height;
				return `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
			})
			.join(' ');
	});

	let colour = $derived.by(() => {
		if (tone !== 'auto') return tone;
		const vs = points.map(Number).filter(Number.isFinite);
		if (vs.length < 2) return 'var(--text-muted)';
		return vs[vs.length - 1] >= vs[0] ? 'var(--color-positive)' : 'var(--color-negative)';
	});
</script>

{#if path}
	<svg {width} {height} viewBox="0 0 {width} {height}" class="overflow-visible {className}" aria-hidden="true">
		<path d={path} fill="none" stroke={colour} stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" />
	</svg>
{:else}
	<span class="text-muted text-[11px]">—</span>
{/if}
