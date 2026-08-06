<!--
  Inspect — one symbol, with the system's reasoning on the chart.

  The panels beside the chart are not general market statistics. Each one is a
  gate the symbol had to clear to be bought at all, shown next to its threshold,
  so "the system likes this" becomes something you can check rather than trust.
-->
<script>
	import { onMount } from 'svelte';
	import { replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { api } from '$lib/api.js';
	import { money, pct, signed, units, ticker, tone, arrow, day } from '$lib/format.js';
	import Card from '$lib/components/ui/Card.svelte';
	import Stat from '$lib/components/ui/Stat.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import Tabs from '$lib/components/ui/Tabs.svelte';
	import EmptyState from '$lib/components/ui/EmptyState.svelte';
	import Skeleton from '$lib/components/ui/Skeleton.svelte';
	import PriceChart from '$lib/components/charts/PriceChart.svelte';

	/** @type {import('$lib/types.js').InstrumentRow[]} */
	let list = $state([]);
	let symbol = $state('');
	let data = $state(/** @type {import('$lib/types.js').Instrument|null} */ (null));
	let loading = $state(true);
	let chartLoading = $state(false);
	let error = $state('');
	let range = $state('250');
	let showTrend = $state(true);
	let showStopBand = $state(false);

	const ranges = [
		{ value: '90', label: '3M' },
		{ value: '250', label: '1Y' },
		{ value: '500', label: '2Y' },
		{ value: '1250', label: 'Max' }
	];

	onMount(async () => {
		try {
			list = await api.instruments();
			const wanted = page.url.searchParams.get('symbol');
			symbol =
				wanted && list.some((i) => i.symbol === wanted) ? wanted : (list[0]?.symbol ?? '');
			if (symbol) await load();
		} catch (/** @type {any} */ e) {
			error = e?.message ?? 'could not load';
		} finally {
			loading = false;
		}
	});

	async function load() {
		if (!symbol) return;
		chartLoading = true;
		error = '';
		try {
			data = await api.instrument(symbol, Number(range));
		} catch (/** @type {any} */ e) {
			error = e?.message ?? 'could not load';
			data = null;
		} finally {
			chartLoading = false;
		}
	}

	/** @param {string} next */
	async function select(next) {
		symbol = next;
		// The URL is the state, so a chart you are looking at can be linked to.
		const url = new URL(page.url);
		url.searchParams.set('symbol', next);
		replaceState(url, {});
		await load();
	}

	/** @type {Partial<import('$lib/types.js').InstrumentStats>} */
	let stats = $derived(data ? data.stats : {});
	/** @type {import('$lib/types.js').HeldPosition|null} */
	let position = $derived(data ? data.position : null);
	let current = $derived(list.find((i) => i.symbol === symbol) ?? null);
</script>

<div class="flex flex-wrap items-center gap-3">
	<h1 class="text-[15px] font-semibold text-primary">Inspect</h1>
	{#if data}
		<Tabs tabs={ranges} value={range} onchange={(/** @type {string} */ v) => { range = v; load(); }} />
		<label class="flex items-center gap-1.5 text-[11px] text-muted">
			<input type="checkbox" bind:checked={showTrend} class="accent-[var(--series-2)]" />
			SMA200
		</label>
		<label class="flex items-center gap-1.5 text-[11px] text-muted">
			<input type="checkbox" bind:checked={showStopBand} class="accent-[var(--series-3)]" />
			ATR stop band
		</label>
	{/if}
</div>

{#if loading}
	<div class="mt-[var(--space-lg)] grid gap-[var(--space-lg)] lg:grid-cols-4">
		<Card class="lg:col-span-3"><Skeleton height="420px" /></Card>
		<Card><Skeleton height="420px" /></Card>
	</div>
{:else if !list.length}
	<Card class="mt-[var(--space-lg)]">
		<EmptyState
			title="No symbol has been traded yet"
			detail="This list comes from the order journal, not the universe — it shows what
				this account actually did, so it fills up with the first cycle that places an order."
		/>
	</Card>
{:else}
	<div class="mt-[var(--space-lg)] grid gap-[var(--space-lg)] lg:grid-cols-4">
		<!-- Watchlist -->
		<Card class="lg:col-span-1 lg:row-span-2" title="Traded symbols" padding={false}>
			<div class="max-h-[560px] overflow-y-auto">
				{#each list as item (item.symbol)}
					<button
						onclick={() => select(item.symbol)}
						class="flex w-full items-center gap-2 border-b border-border-subtle px-4 py-2
							text-left last:border-0 transition-colors
							{item.symbol === symbol ? 'bg-surface-3' : 'hover:bg-surface-2'}"
					>
						<div class="min-w-0 flex-1">
							<div class="flex items-center gap-1.5">
								<span class="text-[12px] font-medium text-primary">{ticker(item.symbol)}</span>
								{#if item.held}
									<span class="h-1.5 w-1.5 rounded-full bg-[var(--color-positive)]"
										title="currently held"></span>
								{/if}
							</div>
							<span class="text-[10px] text-muted">{item.last_bar ?? ''}</span>
						</div>
						<div class="text-right">
							<div class="text-[12px] tnum text-secondary">{money(item.close)}</div>
							<div class="text-[10px] tnum {tone(item.change_pct)}">
								{arrow(item.change_pct)} {signed(item.change_pct, 2, '%')}
							</div>
						</div>
					</button>
				{/each}
			</div>
		</Card>

		<!-- Chart -->
		<Card class="lg:col-span-3" padding={false}
			title={current ? ticker(current.symbol) : symbol}
			subtitle={stats.last_bar ? `last bar ${stats.last_bar}` : ''}>
			{#snippet actions()}
				{#if position}
					<Badge variant="info">held</Badge>
				{:else}
					<Badge variant="neutral">closed</Badge>
				{/if}
			{/snippet}
			<div class="px-[var(--space-sm)] pb-[var(--space-sm)] {chartLoading ? 'opacity-60' : ''}">
				{#if error}
					<div class="flex h-[420px] items-center justify-center text-[12px] text-negative">
						{error}
					</div>
				{:else}
					<PriceChart {data} {showTrend} {showStopBand} height={420} />
				{/if}
			</div>
		</Card>

		<!-- Numbers -->
		<div class="lg:col-span-3 grid gap-[var(--space-lg)] sm:grid-cols-2 xl:grid-cols-4">
			<Card>
				<Stat label="Close" value={money(stats.close)} change={stats.change_pct} size="lg" />
			</Card>
			{#if position}
				<Card>
					<Stat label="Unrealised" value={pct(stats.unrealised_pct)}
						tone={tone(stats.unrealised_pct)}
						hint="entry {money(position.entry_price)}" />
				</Card>
				<Card>
					<Stat label="Room to stop" value={pct(stats.stop_room_pct)}
						tone={Number(stats.stop_room_pct) < 3 ? 'text-negative' : 'text-primary'}
						hint="stop {money(position.stop)}" />
				</Card>
				<Card>
					<Stat label="Units" value={units(position.units)}
						hint="high water {money(position.high_water)}" />
				</Card>
			{:else}
				<Card class="sm:col-span-2 xl:col-span-3">
					<EmptyState title="Not currently held"
						detail="The chart still shows every fill this account made against it." />
				</Card>
			{/if}
		</div>

		<!-- Why the system holds it -->
		<Card class="lg:col-span-3" title="Why the system holds this"
			subtitle="each row is a gate it had to clear, shown against its threshold">
			<div class="grid gap-[var(--space-lg)] sm:grid-cols-2 xl:grid-cols-4">
				<div class="flex flex-col gap-1">
					<span class="text-[10px] uppercase tracking-[0.06em] text-muted">Above SMA200</span>
					<div class="flex items-baseline gap-2">
						<span class="text-[15px] font-semibold tnum text-primary">{money(stats.sma200)}</span>
						{#if stats.above_trend === true}
							<Badge variant="positive">pass</Badge>
						{:else if stats.above_trend === false}
							<Badge variant="negative">fail</Badge>
						{/if}
					</div>
					<span class="text-[11px] text-muted">close {money(stats.close)}</span>
				</div>

				<div class="flex flex-col gap-1">
					<span class="text-[10px] uppercase tracking-[0.06em] text-muted">Volatility</span>
					<div class="flex items-baseline gap-2">
						<span class="text-[15px] font-semibold tnum text-primary">{pct(stats.volatility, 1)}</span>
						{#if stats.volatility_in_band === true}
							<Badge variant="positive">in band</Badge>
						{:else if stats.volatility_in_band === false}
							<Badge variant="warning">outside</Badge>
						{/if}
					</div>
					<span class="text-[11px] text-muted">
						band {stats.volatility_band?.[0]}–{stats.volatility_band?.[1]}%
					</span>
				</div>

				<div class="flex flex-col gap-1">
					<span class="text-[10px] uppercase tracking-[0.06em] text-muted">RSI(4)</span>
					<span class="text-[15px] font-semibold tnum text-primary">{money(stats.rsi4, 1)}</span>
					<span class="text-[11px] text-muted">ranked lowest-first at entry</span>
				</div>

				<div class="flex flex-col gap-1">
					<span class="text-[10px] uppercase tracking-[0.06em] text-muted">ATR(40)</span>
					<span class="text-[15px] font-semibold tnum text-primary">{money(stats.atr40)}</span>
					<span class="text-[11px] text-muted">initial stop = 1.5 × ATR below entry</span>
				</div>
			</div>
		</Card>

		<!-- Fills -->
		<Card class="lg:col-span-3" title="Fills against this symbol" padding={false}>
			{#if !data?.markers?.length}
				<EmptyState title="No fill on this chart's window"
					detail="Widen the range, or this symbol was ordered but never filled." />
			{:else}
				<div class="overflow-x-auto">
					<table class="w-full text-[12px]">
						<thead>
							<tr class="border-b border-border-subtle text-[10px] uppercase tracking-[0.06em] text-muted">
								<th class="px-4 py-2 text-left font-medium">Date</th>
								<th class="px-4 py-2 text-left font-medium">Side</th>
								<th class="px-4 py-2 text-right font-medium">Price</th>
								<th class="px-4 py-2 text-right font-medium">Units</th>
								<th class="px-4 py-2 text-right font-medium">Cycle</th>
							</tr>
						</thead>
						<tbody>
							{#each data.markers as m (m.time + m.side + m.price)}
								<tr class="border-b border-border-subtle last:border-0">
									<td class="px-4 py-2 text-secondary">{day(m.time)}</td>
									<td class="px-4 py-2">
										<Badge variant={m.side === 'buy' ? 'positive' : 'negative'}>
											{m.side}
										</Badge>
									</td>
									<td class="px-4 py-2 text-right tnum text-secondary">{money(m.price)}</td>
									<td class="px-4 py-2 text-right tnum text-muted">{units(m.quantity)}</td>
									<td class="px-4 py-2 text-right tnum text-muted">{m.cycle}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
			{/if}
		</Card>
	</div>
{/if}
