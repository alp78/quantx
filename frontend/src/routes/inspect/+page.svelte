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
	import { api } from '#lib/api.js';
	import { money, pct, signed, units, ticker, tone, arrow, day } from '#lib/format.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Tabs from '#lib/components/ui/Tabs.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';
	import PriceChart from '#lib/components/charts/PriceChart.svelte';
	import Search from 'lucide-svelte/icons/search';

	/** @type {import('#lib/types.js').InstrumentRow[]} */
	let list = $state([]);
	let symbol = $state('');
	let data = $state(/** @type {import('#lib/types.js').Instrument|null} */ (null));
	let loading = $state(true);
	let chartLoading = $state(false);
	let error = $state('');
	let range = $state('250');
	let showTrend = $state(true);
	let showStopBand = $state(false);
	let query = $state('');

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
		const url = new URL(page.url.href);
		url.searchParams.set('symbol', next);
		replaceState(url, {});
		await load();
	}

	/** @type {Partial<import('#lib/types.js').InstrumentStats>} */
	let stats = $derived(data ? data.stats : {});
	/** @type {import('#lib/types.js').HeldPosition|null} */
	let position = $derived(data ? data.position : null);
	let shown = $derived(
		query.trim()
			? list.filter((i) => i.symbol.toLowerCase().includes(query.trim().toLowerCase()))
			: list
	);
	let heldCount = $derived(list.filter((i) => i.held).length);
</script>

{#snippet chip(/** @type {string} */ label, /** @type {boolean} */ on, /** @type {string} */ color, /** @type {() => void} */ flip)}
	<button
		type="button"
		aria-pressed={on}
		onclick={flip}
		class="flex cursor-pointer items-center gap-2 rounded-full border px-3 py-1
			text-[length:var(--text-xs)] font-medium transition-colors
			{on
				? 'border-border-strong bg-surface-2 text-primary'
				: 'border-border-default bg-transparent text-muted hover:text-secondary'}"
	>
		<i class="h-0.5 w-3.5 rounded-full" style="background: {on ? color : 'var(--text-disabled)'}"></i>
		{label}
	</button>
{/snippet}

{#if loading}
	<div class="grid gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
		<Card><Skeleton height="520px" /></Card>
		<Card><Skeleton height="520px" /></Card>
	</div>
{:else if !list.length}
	<Card>
		<EmptyState
			title="No symbol has been traded yet"
			detail="This list comes from the order journal, not the universe — it shows what
				this account actually did, so it fills up with the first cycle that places an order."
		/>
	</Card>
{:else}
	<!-- Phone and tablet: the watchlist collapses to a picker. -->
	<label class="mb-4 flex flex-col gap-1.5 lg:hidden">
		<span class="label">Symbol</span>
		<select
			value={symbol}
			onchange={(event) => select(event.currentTarget.value)}
			class="mono rounded-[var(--radius-md)] border border-border-default bg-surface-1 px-3 py-2.5
				text-[length:var(--text-base)] text-primary"
		>
			{#each list as item (item.symbol)}
				<option value={item.symbol}>{ticker(item.symbol)}{item.held ? ' · held' : ''}</option>
			{/each}
		</select>
	</label>

	<div class="grid items-start gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
		<!-- Watchlist -->
		<Card class="sticky top-[calc(var(--topbar-height)+28px)] hidden lg:block" padding={false}
			title="Traded symbols" subtitle="{heldCount} held · {list.length - heldCount} closed">
			<div class="px-[var(--space-xl)] pb-3">
				<label class="flex items-center gap-2 rounded-[var(--radius-md)] border border-border-default
					bg-surface-0 px-3 py-1.5 focus-within:border-[var(--accent-primary)]">
					<Search size={14} class="text-muted" />
					<input
						bind:value={query}
						type="search"
						placeholder="Filter"
						aria-label="Filter symbols"
						class="w-full border-0 bg-transparent text-[length:var(--text-sm)] text-primary
							outline-none placeholder:text-disabled"
					/>
				</label>
			</div>
			<div class="max-h-[calc(100vh-270px)] overflow-y-auto border-t border-border-subtle">
				{#each shown as item (item.symbol)}
					{const on = $derived(item.symbol === symbol)}
					<button
						onclick={() => select(item.symbol)}
						aria-current={on ? 'true' : undefined}
						class="flex w-full cursor-pointer items-center gap-3 border-0 border-b border-l-2
							border-border-subtle bg-transparent px-[calc(var(--space-xl)-2px)] py-2.5 text-left
							transition-colors last:border-b-0
							{on ? 'border-l-[var(--accent-primary)] bg-[var(--accent-bg)]' : 'border-l-transparent hover:bg-surface-2'}"
					>
						<div class="min-w-0 flex-1">
							<div class="flex items-center gap-2">
								<span class="mono text-[length:var(--text-sm)] font-medium text-primary">
									{ticker(item.symbol)}
								</span>
								{#if item.held}<Badge variant="accent">held</Badge>{/if}
							</div>
						</div>
						<div class="text-right">
							<div class="text-[length:var(--text-sm)] text-secondary tnum">{money(item.close)}</div>
							<div class="text-[length:var(--text-xs)] tnum {tone(item.change_pct)}">
								{arrow(item.change_pct)} {signed(item.change_pct, 2, '%')}
							</div>
						</div>
					</button>
				{:else}
					<p class="m-0 px-[var(--space-xl)] py-6 text-center text-[length:var(--text-sm)] text-muted">
						No traded symbol matches “{query}”.
					</p>
				{/each}
			</div>
		</Card>

		<div class="flex min-w-0 flex-col gap-5">
			<!-- Chart -->
			<Card padding={false}>
				<div class="flex flex-wrap items-end gap-x-6 gap-y-3 px-[var(--space-xl)] pt-[var(--space-xl)]">
					<div>
						<div class="flex items-center gap-2.5">
							<h2 class="mono m-0 text-[22px] font-semibold leading-none tracking-[-0.02em] text-primary">
								{ticker(symbol)}
							</h2>
							{#if position}
								<Badge variant="accent" dot>held</Badge>
							{:else}
								<Badge variant="neutral">closed</Badge>
							{/if}
						</div>
						<div class="mt-2 flex items-baseline gap-2.5">
							<span class="text-[length:var(--text-xl)] font-semibold leading-none tracking-[-0.02em] text-primary">
								{money(stats.close)}
							</span>
							<span class="text-[length:var(--text-sm)] font-medium tnum {tone(stats.change_pct)}">
								{arrow(stats.change_pct)} {signed(stats.change_pct, 2, '%')}
							</span>
							<span class="text-[length:var(--text-xs)] text-muted">
								{stats.last_bar ? `last bar ${day(stats.last_bar)}` : ''}
							</span>
						</div>
					</div>
					<div class="ml-auto flex flex-wrap items-center gap-2">
						{@render chip('SMA 200', showTrend, 'var(--series-2)', () => (showTrend = !showTrend))}
						{@render chip('ATR stop band', showStopBand, 'var(--series-3)', () => (showStopBand = !showStopBand))}
						<Tabs tabs={ranges} value={range} label="Chart range"
							onchange={(/** @type {string} */ v) => { range = v; load(); }} />
					</div>
				</div>
				<div class="px-2 pb-2 pt-3 transition-opacity {chartLoading ? 'opacity-50' : ''}">
					{#if error}
						<div class="flex h-[440px] items-center justify-center text-[length:var(--text-sm)] text-negative">
							{error}
						</div>
					{:else}
						<PriceChart {data} {showTrend} {showStopBand} height={440} />
					{/if}
				</div>
			</Card>

			<!-- The position, if there is one -->
			{#if position}
				<div class="grid gap-5 sm:grid-cols-3">
					<Card>
						<Stat label="Unrealised" value={signed(stats.unrealised_pct, 2, '%')} size="lg"
							tone={tone(stats.unrealised_pct)}
							hint="entered at {money(position.entry_price)} on {day(position.entry_time)}" />
					</Card>
					<Card>
						<Stat label="Room to the stop" value={pct(stats.stop_room_pct)} size="lg"
							tone={Number(stats.stop_room_pct) < 3 ? 'text-negative' : 'text-primary'}
							hint="stop at {money(position.stop)} · a close below it sells at the next open" />
					</Card>
					<Card>
						<Stat label="Units" value={units(position.units)} size="lg"
							hint="high-water mark {money(position.high_water)}" />
					</Card>
				</div>
			{/if}

			<!-- Why the system holds it -->
			<Card title={position ? 'Why the system holds this' : 'Where it stands against the entry rules'}
				subtitle="Each of these is a gate a symbol must clear to be bought, shown against its threshold">
				<div class="grid gap-x-6 gap-y-5 sm:grid-cols-2 xl:grid-cols-4">
					<div class="flex flex-col gap-1.5">
						<span class="label">Trend · above SMA 200</span>
						<div class="flex items-center gap-2.5">
							<span class="text-[length:var(--text-lg)] font-semibold leading-none text-primary">{money(stats.sma200)}</span>
							{#if stats.above_trend === true}
								<Badge variant="positive" dot>pass</Badge>
							{:else if stats.above_trend === false}
								<Badge variant="negative" dot>fail</Badge>
							{/if}
						</div>
						<span class="text-[length:var(--text-sm)] text-muted">against a close of {money(stats.close)}</span>
					</div>

					<div class="flex flex-col gap-1.5">
						<span class="label">Volatility · inside the band</span>
						<div class="flex items-center gap-2.5">
							<span class="text-[length:var(--text-lg)] font-semibold leading-none text-primary">{pct(stats.volatility, 1)}</span>
							{#if stats.volatility_in_band === true}
								<Badge variant="positive" dot>pass</Badge>
							{:else if stats.volatility_in_band === false}
								<Badge variant="warning" dot>outside</Badge>
							{/if}
						</div>
						<span class="text-[length:var(--text-sm)] text-muted">
							band {stats.volatility_band?.[0]}–{stats.volatility_band?.[1]}%, annualised
						</span>
					</div>

					<div class="flex flex-col gap-1.5">
						<span class="label">Rank · RSI(4)</span>
						<span class="text-[length:var(--text-lg)] font-semibold leading-none text-primary">{money(stats.rsi4, 1)}</span>
						<span class="text-[length:var(--text-sm)] text-muted">candidates are taken lowest first</span>
					</div>

					<div class="flex flex-col gap-1.5">
						<span class="label">Stop distance · ATR(40)</span>
						<span class="text-[length:var(--text-lg)] font-semibold leading-none text-primary">{money(stats.atr40)}</span>
						<span class="text-[length:var(--text-sm)] text-muted">initial stop sits 1.5 × ATR below entry</span>
					</div>
				</div>
			</Card>

			<!-- Fills -->
			<Card title="Fills against this symbol" subtitle="Every execution this account made, on the bar it happened" padding={false}>
				{#if !data?.markers?.length}
					<EmptyState title="No fill inside this window"
						detail="Widen the range, or this symbol was ordered but never filled." />
				{:else}
					<div class="overflow-x-auto">
						<table class="tbl">
							<thead>
								<tr>
									<th>Date</th>
									<th>Side</th>
									<th class="num">Price</th>
									<th class="num">Units</th>
									<th class="num">Cycle</th>
								</tr>
							</thead>
							<tbody>
								{#each data.markers as m (m.time + m.side + m.price)}
									<tr>
										<td class="strong">{day(m.time)}</td>
										<td><Badge variant="neutral">{m.side}</Badge></td>
										<td class="num">{money(m.price)}</td>
										<td class="num dim">{units(m.quantity)}</td>
										<td class="num dim mono">{m.cycle}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</Card>
		</div>
	</div>
{/if}
