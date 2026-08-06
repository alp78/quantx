<!-- Overview — the five things that decide whether today needs you. -->
<script>
	import { base } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '$lib/api.js';
	import { money, ratio, pct, ticker, tone, arrow } from '$lib/format.js';
	import Card from '$lib/components/ui/Card.svelte';
	import Stat from '$lib/components/ui/Stat.svelte';
	import Badge from '$lib/components/ui/Badge.svelte';
	import EmptyState from '$lib/components/ui/EmptyState.svelte';
	import Skeleton from '$lib/components/ui/Skeleton.svelte';
	import EquityChart from '$lib/components/charts/EquityChart.svelte';

	let summary = $state(/** @type {import('$lib/types.js').Summary|null} */ (null));
	/** @type {import('$lib/types.js').EquityPoint[]} */
	let equity = $state([]);
	/** @type {import('$lib/types.js').PositionRow[]} */
	let positions = $state([]);
	let loading = $state(true);
	let error = $state('');

	onMount(async () => {
		try {
			[summary, equity, positions] = await Promise.all([
				api.summary(),
				api.equity(),
				api.positions()
			]);
		} catch (/** @type {any} */ e) {
			error = e?.message ?? 'could not load';
		} finally {
			loading = false;
		}
	});

	let curve = $derived(
		equity.map((p) => ({ time: p.at.slice(0, 10), value: p.equity }))
	);
	// Tightest stop first: that is the order the question gets asked in.
	let byRisk = $derived([...positions].sort((a, b) => a.stop_distance - b.stop_distance));
</script>

<h1 class="mb-[var(--space-lg)] text-[15px] font-semibold text-primary">Overview</h1>

{#if error}
	<Card><p class="text-[12px] text-negative">{error}</p></Card>
{:else if loading}
	<div class="grid gap-[var(--space-lg)] sm:grid-cols-2 lg:grid-cols-4">
		{#each Array(4) as _, i (i)}<Card><Skeleton height="3rem" /></Card>{/each}
	</div>
{:else if summary}
	<div class="grid gap-[var(--space-lg)] sm:grid-cols-2 lg:grid-cols-4">
		<Card><Stat label="Equity" value={money(summary.equity)} size="lg" /></Card>
		<Card>
			<Stat
				label="Drawdown from peak"
				value={ratio(summary.drawdown)}
				hint="peak {money(summary.peak_equity)}"
				tone={summary.drawdown > 0.05 ? 'text-negative' : 'text-primary'}
			/>
		</Card>
		<Card>
			<Stat label="Kill switch" value={summary.state}
				tone={summary.state === 'NORMAL' ? 'text-positive' : 'text-negative'} />
		</Card>
		<Card>
			<Stat
				label="Execution cost"
				value={summary.execution.settled ? `${summary.execution.mean_bps.toFixed(0)} bps` : '—'}
				hint={summary.execution.settled
					? `${summary.execution.settled} settled, ${summary.execution.open} resting`
					: 'no order has settled yet'}
			/>
		</Card>
	</div>

	<div class="mt-[var(--space-lg)] grid gap-[var(--space-lg)] lg:grid-cols-3">
		<Card class="lg:col-span-2" title="Equity" subtitle="one point per cycle" padding={false}>
			<div class="px-[var(--space-md)] pb-[var(--space-md)]">
				<EquityChart points={curve} />
			</div>
		</Card>

		<Card title="Closed trades" subtitle="realised, not marked">
			{#if summary.trades.n === 0}
				<EmptyState
					title="Nothing has closed yet"
					detail="A trend system holding for months takes a while to produce its first
						closed trade. That is the system working, not a fault."
				/>
			{:else}
				<div class="flex flex-col gap-[var(--space-lg)]">
					<Stat label="Trades" value={summary.trades.n} />
					<Stat label="Win rate" value={ratio(summary.trades.win_rate)}
						hint={summary.trades.enough_to_infer
							? 'enough trades to mean something'
							: 'too few trades to infer from'} />
					<Stat label="Realised P/L" value={money(summary.trades.total_pnl)}
						tone={tone(summary.trades.total_pnl)} />
				</div>
			{/if}
		</Card>
	</div>

	<Card class="mt-[var(--space-lg)]" title="Book" subtitle="tightest stop first" padding={false}>
		{#if !byRisk.length}
			<EmptyState title="Nothing held" />
		{:else}
			<div class="overflow-x-auto">
				<table class="w-full text-[12px]">
					<thead>
						<tr class="border-b border-border-subtle text-[10px] uppercase tracking-[0.06em] text-muted">
							<th class="px-4 py-2 text-left font-medium">Symbol</th>
							<th class="px-4 py-2 text-right font-medium">Entry</th>
							<th class="px-4 py-2 text-right font-medium">Stop</th>
							<th class="px-4 py-2 text-right font-medium">Room</th>
							<th class="px-4 py-2 text-right font-medium">Held</th>
							<th class="px-4 py-2 text-right font-medium"></th>
						</tr>
					</thead>
					<tbody>
						{#each byRisk as p (p.symbol)}
							<tr class="border-b border-border-subtle last:border-0 hover:bg-surface-2">
								<td class="px-4 py-2">
									<a class="font-medium text-primary hover:text-accent"
										href="{base}/inspect?symbol={p.symbol}">{ticker(p.symbol)}</a>
								</td>
								<td class="px-4 py-2 text-right tnum text-secondary">{money(p.entry_price)}</td>
								<td class="px-4 py-2 text-right tnum text-secondary">{money(p.stop)}</td>
								<td class="px-4 py-2 text-right tnum {p.stop_distance < 0.03 ? 'text-negative' : 'text-secondary'}">
									{ratio(p.stop_distance)}
								</td>
								<td class="px-4 py-2 text-right tnum text-muted">{p.days_held}d</td>
								<td class="px-4 py-2 text-right">
									{#if p.stop_distance < 0.03}<Badge variant="negative">near stop</Badge>{/if}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	</Card>
{/if}
