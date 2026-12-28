<!--
  Histogram — a distribution around zero.

  The subject is a SIGN (gain or loss, cheaper or dearer than planned), so the
  two sides take the diverging poles and zero is a labelled reference line.
  Blue against red rather than green against red: on this surface green/red
  separates by ΔE 5.2 under deuteranopia, below the 8 a pair needs.

  Every bin is reachable by hover and by keyboard, and the readout above the
  plot says in words what the bar under the pointer means — a tooltip is an
  extra way to read the chart, never the only one. The table on the same page
  is the full record.
-->
<script>
	/** @type {{values?: number[], bins?: number, height?: number, format?: (v: number) => string,
	 *   lowLabel?: string, highLabel?: string, unit?: string, class?: string}} */
	let {
		values = [],
		bins = 16,
		height = 168,
		format = (/** @type {number} */ v) => v.toFixed(1),
		lowLabel = 'below zero',
		highLabel = 'above zero',
		unit = 'values',
		class: className = ''
	} = $props();

	const W = 640;
	const PAD = { top: 8, bottom: 22, side: 4 };

	let clean = $derived(values.map(Number).filter(Number.isFinite));

	let model = $derived.by(() => {
		if (clean.length < 2) return null;
		const lo = Math.min(0, ...clean);
		const hi = Math.max(0, ...clean);
		const span = hi - lo || 1;
		// Bin edges are placed so that zero is always an edge: a bar straddling
		// zero would mix gains and losses under one colour.
		const step = span / bins;
		const below = Math.max(lo < 0 ? 1 : 0, Math.round(-lo / step));
		const above = Math.max(hi > 0 ? 1 : 0, bins - below);
		const wLo = below ? -lo / below : 0;
		const wHi = above ? hi / above : 0;
		/** @type {{from: number, to: number, n: number}[]} */
		const out = [];
		for (let i = 0; i < below; i++) out.push({ from: lo + i * wLo, to: lo + (i + 1) * wLo, n: 0 });
		for (let i = 0; i < above; i++) out.push({ from: i * wHi, to: (i + 1) * wHi, n: 0 });
		for (const v of clean) {
			let k = out.findIndex((b) => v >= b.from && v < b.to);
			if (k < 0) k = v >= hi ? out.length - 1 : 0;
			out[k].n += 1;
		}
		const peak = Math.max(1, ...out.map((b) => b.n));
		const plot = height - PAD.top - PAD.bottom;
		const slot = (W - PAD.side * 2) / out.length;
		return {
			lo,
			hi,
			zero: PAD.side + below * slot,
			bars: out.map((b, i) => {
				const h = b.n ? Math.max(3, (b.n / peak) * plot) : 0;
				return {
					...b,
					// 2px surface gap between neighbours, capped thickness.
					x: PAD.side + i * slot + 1,
					w: Math.max(2, Math.min(slot - 2, 28)),
					cx: PAD.side + i * slot + slot / 2,
					y: PAD.top + plot - h,
					h,
					low: b.to <= 0
				};
			})
		};
	});

	/** @type {{from: number, to: number, n: number, low: boolean}|null} */
	let active = $state(null);
</script>

{#if !model}
	<p class="py-8 text-center text-[length:var(--text-sm)] text-muted">
		Not enough {unit} yet to draw a distribution.
	</p>
{:else}
	<div class={className}>
		<div class="mb-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-[length:var(--text-xs)] text-muted">
			<span class="flex items-center gap-1.5">
				<i class="h-2.5 w-2.5 rounded-[3px]" style="background: var(--pole-low)"></i>{lowLabel}
			</span>
			<span class="flex items-center gap-1.5">
				<i class="h-2.5 w-2.5 rounded-[3px]" style="background: var(--pole-high)"></i>{highLabel}
			</span>
			<span class="ml-auto tnum text-secondary" aria-live="polite">
				{#if active}
					{format(active.from)} to {format(active.to)} · {active.n}
					{active.n === 1 ? unit.replace(/s$/, '') : unit}
				{:else}
					{clean.length} {unit}
				{/if}
			</span>
		</div>
		<svg viewBox="0 0 {W} {height}" class="block w-full" role="img"
			aria-label="Distribution of {clean.length} {unit}, from {format(model.lo)} to {format(model.hi)}">
			<line x1={PAD.side} x2={W - PAD.side} y1={height - PAD.bottom} y2={height - PAD.bottom}
				stroke="var(--axis-line)" stroke-width="1" />
			{#each model.bars as bar (bar.from)}
				<!-- Rounded at the data end, square at the baseline. -->
				{#if bar.h > 0}
					<path
						d="M{bar.x},{bar.y + bar.h} V{bar.y + Math.min(4, bar.h)} Q{bar.x},{bar.y} {bar.x + Math.min(4, bar.w / 2)},{bar.y}
							H{bar.x + bar.w - Math.min(4, bar.w / 2)} Q{bar.x + bar.w},{bar.y} {bar.x + bar.w},{bar.y + Math.min(4, bar.h)}
							V{bar.y + bar.h} Z"
						fill={bar.low ? 'var(--pole-low)' : 'var(--pole-high)'}
						opacity={active && active !== bar ? 0.45 : 1}
					/>
				{/if}
				<!-- The hit target is the whole column, not the mark. It takes keyboard
				     focus on purpose: without it the readout would be hover-only. -->
				<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
				<rect
					x={bar.cx - (W - PAD.side * 2) / model.bars.length / 2}
					y="0"
					width={(W - PAD.side * 2) / model.bars.length}
					height={height - PAD.bottom}
					fill="transparent"
					tabindex="0"
					role="img"
					aria-label="{format(bar.from)} to {format(bar.to)}: {bar.n}"
					onmouseenter={() => (active = bar)}
					onmouseleave={() => (active = null)}
					onfocus={() => (active = bar)}
					onblur={() => (active = null)}
				/>
			{/each}
			<!-- Zero: dashed, in a text colour, named. -->
			<line x1={model.zero} x2={model.zero} y1="2" y2={height - PAD.bottom}
				stroke="var(--text-secondary)" stroke-width="1.5" stroke-dasharray="6 4" />
			<g font-size="12" fill="var(--text-muted)" style="font-variant-numeric: tabular-nums">
				<text x={PAD.side} y={height - 5}>{format(model.lo)}</text>
				{#if model.zero > 70 && model.zero < W - 70}
					<text x={model.zero} y={height - 5} text-anchor="middle">0</text>
				{/if}
				<text x={W - PAD.side} y={height - 5} text-anchor="end">{format(model.hi)}</text>
			</g>
		</svg>
	</div>
{/if}
