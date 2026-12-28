<!--
  Overview — whether today needs you.

  Read top to bottom it answers, in order: what the account is worth, how far
  that is from the level where the system stops itself, what is closest to
  being sold, and whether the nightly cycle has been running. Everything else
  lives on its own page.
-->
<script>
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { usd, usdSigned, ratio, tone, day, ago } from '#lib/format.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Meter from '#lib/components/ui/Meter.svelte';
	import Tabs from '#lib/components/ui/Tabs.svelte';
	import StopRoom from '#lib/components/ui/StopRoom.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';
	import EquityChart from '#lib/components/charts/EquityChart.svelte';
	import ArrowRight from 'lucide-svelte/icons/arrow-right';

	let summary = $state(/** @type {import('#lib/types.js').Summary|null} */ (null));
	/** @type {import('#lib/types.js').EquityPoint[]} */
	let equity = $state([]);
	let book = $state(/** @type {import('#lib/types.js').Book|null} */ (null));
	/** @type {import('#lib/types.js').CycleRow[]} */
	let cycles = $state([]);
	let loading = $state(true);
	let error = $state('');
	let range = $state('0');

	// Trading days, not calendar days: one point per cycle, one cycle a session.
	const ranges = [
		{ value: '21', label: '1M' },
		{ value: '63', label: '3M' },
		{ value: '0', label: 'All' }
	];

	onMount(async () => {
		try {
			[summary, equity, book, cycles] = await Promise.all([
				api.summary(),
				api.equity(),
				api.book().catch(() => null),
				api.cycles().catch(() => [])
			]);
		} catch (/** @type {any} */ e) {
			error = e?.message ?? 'could not load';
		} finally {
			loading = false;
		}
	});

	let curve = $derived(equity.map((p) => ({ time: p.at.slice(0, 10), value: p.equity })));
	let sinceStart = $derived(
		summary?.equity && equity.length > 1 && equity[0].equity
			? (summary.equity / equity[0].equity - 1) * 100
			: null
	);
	let limits = $derived(summary?.limits ?? null);
	let severity = $derived(
		/** @type {'accent'|'warning'|'negative'} */ (
			!summary || !limits
				? 'accent'
				: summary.drawdown >= limits.halt
					? 'negative'
					: summary.drawdown >= limits.reduce
						? 'warning'
						: 'accent'
		)
	);
	/** @type {Record<string, {label: string, variant: string}>} */
	const states = {
		NORMAL: { label: 'Trading normally', variant: 'positive' },
		REDUCE: { label: 'Sizing down', variant: 'warning' },
		HALT: { label: 'No new entries', variant: 'negative' },
		FLATTEN: { label: 'Flattening the book', variant: 'negative' }
	};
	// Not called `state`: a variable of that name turns every `$state` rune in
	// the file into a store subscription.
	let mode = $derived(
		summary ? (states[summary.state] ?? { label: summary.state, variant: 'neutral' }) : null
	);
	let unrealised = $derived(
		book ? book.positions.reduce((sum, p) => sum + (p.unrealised ?? 0), 0) : null
	);
	let rooms = $derived(
		(book?.positions ?? []).map((p) => ({ symbol: p.symbol, room: p.stop_room }))
	);
	let recent = $derived(cycles.slice(0, 6));
</script>

{#if error}
	<Card><p class="m-0 text-[length:var(--text-sm)] text-negative">{error}</p></Card>
{:else if loading}
	<div class="grid gap-5 lg:grid-cols-3">
		<Card class="lg:col-span-2"><Skeleton height="388px" /></Card>
		<Card><Skeleton height="388px" /></Card>
	</div>
{:else if summary}
	<div class="grid gap-5 lg:grid-cols-3">
		<!-- The one number this page leads with. -->
		<Card class="lg:col-span-2" padding={false}>
			<div class="px-[var(--space-xl)] pt-[var(--space-xl)]">
				<div class="flex items-center justify-between gap-4">
					<span class="label">Account equity</span>
					<Tabs tabs={ranges} value={range} label="Chart range"
						onchange={(/** @type {string} */ v) => (range = v)} />
				</div>
				<Stat
					class="mt-1"
					value={usd(summary.equity)}
					size="hero"
					change={sinceStart}
					changeLabel="since the first cycle"
				/>
			</div>
			<div class="px-2 pb-2 pt-3">
				<EquityChart points={curve} days={Number(range)} peak={summary.peak_equity} height={284} />
			</div>
		</Card>

		<Card title="Kill switch" subtitle="Drawdown from the peak, against the levels where the system stops itself">
			{#snippet actions()}
				{#if mode}<Badge variant={mode.variant} dot>{mode.label}</Badge>{/if}
			{/snippet}
			<div class="flex flex-col gap-6">
				<Stat
					value={ratio(summary.drawdown)}
					size="lg"
					hint="below the peak of {usd(summary.peak_equity)}"
					tone={severity === 'negative' ? 'text-negative' : severity === 'warning' ? 'text-warning' : 'text-primary'}
				/>
				{#if limits}
					<Meter
						value={summary.drawdown}
						max={limits.flatten}
						tone={severity}
						label="Drawdown against the flatten level"
						ticks={[
							{ at: limits.reduce, label: `reduce ${ratio(limits.reduce, 0)}` },
							{ at: limits.halt, label: `halt ${ratio(limits.halt, 0)}` },
							{ at: limits.flatten, label: `flatten ${ratio(limits.flatten, 0)}` }
						]}
					/>
					<p class="m-0 text-[length:var(--text-sm)] leading-relaxed text-muted">
						Position sizes are cut at {ratio(limits.reduce, 0)}, new entries stop at
						{ratio(limits.halt, 0)}, and the whole book is closed at {ratio(limits.flatten, 0)}.
						A flatten latches until a person re-arms it.
					</p>
				{/if}
			</div>
		</Card>
	</div>

	<div class="mt-5 grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		<Card>
			<Stat
				label="Open positions"
				value={summary.positions}
				size="lg"
				hint={book && book.equity
					? `${ratio(book.invested / book.equity, 0)} invested · ${usd(book.cash)} in cash`
					: ''}
			/>
		</Card>
		<Card>
			<Stat
				label="Unrealised P/L"
				value={usdSigned(unrealised)}
				size="lg"
				tone={tone(unrealised)}
				hint="open positions at the last cycle's marks"
			/>
		</Card>
		<Card>
			<Stat
				label="Realised P/L"
				value={usdSigned(summary.trades.total_pnl)}
				size="lg"
				tone={tone(summary.trades.total_pnl)}
				hint={summary.trades.n
					? `${summary.trades.n} closed · ${ratio(summary.trades.win_rate, 0)} won${summary.trades.enough_to_infer ? '' : ' · too few to infer from'}`
					: 'nothing has closed yet'}
			/>
		</Card>
		<Card>
			<Stat
				label="Execution cost"
				value={summary.execution.settled ? `${summary.execution.mean_bps.toFixed(1)} bps` : '—'}
				size="lg"
				hint={summary.execution.settled
					? `mean over ${summary.execution.settled} fills, against the decision price`
					: 'no order has settled yet'}
			/>
		</Card>
	</div>

	<div class="mt-5 grid gap-5 lg:grid-cols-3">
		<Card class="lg:col-span-2" title="Closest to their stops"
			subtitle="Distance from the last mark down to the stop — the positions most likely to be sold next">
			{#snippet actions()}
				<a href={resolve('/book')} class="link flex items-center gap-1 text-[length:var(--text-sm)]">
					Whole book <ArrowRight size={14} />
				</a>
			{/snippet}
			{#if rooms.length}
				<StopRoom rows={rooms} limit={8} />
			{:else}
				<EmptyState title="Nothing held"
					detail="The system is in cash. Entries need a symbol above its 200-day average and a free slot." />
			{/if}
		</Card>

		<Card title="Recent cycles" subtitle="One run per session, after the close" padding={false}>
			{#snippet actions()}
				<a href={resolve('/system')} class="link flex items-center gap-1 text-[length:var(--text-sm)]">
					All <ArrowRight size={14} />
				</a>
			{/snippet}
			{#if recent.length}
				<ul class="m-0 list-none p-0">
					{#each recent as c (c.cycle_id)}
						<li class="flex items-center gap-3 border-b border-border-subtle px-[var(--space-xl)] py-2.5 last:border-0">
							<div class="min-w-0 flex-1">
								<div class="text-[length:var(--text-sm)] font-medium text-primary">{day(c.at)}</div>
								<div class="text-[length:var(--text-xs)] text-muted tnum">
									{c.entries} in · {c.exits} out · {(c.duration_ms / 1000).toFixed(1)}s
								</div>
							</div>
							{#if c.halted}
								<Badge variant="negative" dot>halted</Badge>
							{:else if c.outcome === 'ok'}
								<Badge variant="positive" dot>ok</Badge>
							{:else}
								<Badge variant="warning" dot>{c.outcome}</Badge>
							{/if}
						</li>
					{/each}
				</ul>
				<p class="m-0 border-t border-border-subtle px-[var(--space-xl)] py-3 text-[length:var(--text-xs)] text-muted">
					Last ran {ago(recent[0].at)}.
				</p>
			{:else}
				<EmptyState title="No cycle has run yet"
					detail="This fills from the first run. Nothing backfills." />
			{/if}
		</Card>
	</div>
{/if}
