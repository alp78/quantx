<!--
  System — did every cycle run, and what did it decide.

  Two records, one page: the cycles themselves, and the funnel that says why
  candidates did not become entries. "Nothing happened last night" is only
  reassuring if the page can also say why nothing happened.
-->
<script>
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { usd, ratio, when, ago, day } from '#lib/format.js';
	import { createSort } from '#lib/sort.svelte.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Th from '#lib/components/ui/Th.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';
	import ShowMore from '#lib/components/ui/ShowMore.svelte';

	/** @type {import('#lib/types.js').CycleRow[]} */
	let cycles = $state([]);
	/** @type {import('#lib/types.js').FunnelRow[]} */
	let funnel = $state([]);
	let loading = $state(true);
	let limit = $state(20);

	const sort = createSort('at', 'desc');

	onMount(async () => {
		[cycles, funnel] = await Promise.all([
			api.cycles().catch(() => []),
			api.funnel().catch(() => [])
		]);
		loading = false;
	});

	let sorted = $derived(sort.apply(cycles));
	let failed = $derived(cycles.filter((c) => c.outcome !== 'ok' || c.halted).length);
	let meanSeconds = $derived(
		cycles.length ? cycles.reduce((sum, c) => sum + c.duration_ms, 0) / cycles.length / 1000 : 0
	);
	// A window of nights rather than the last one: on most nights the book is
	// full and nothing is offered a slot, so a single cycle is usually a row of
	// zeros. Summed over a month the pattern shows.
	const WINDOW = 20;
	let recent = $derived(funnel.slice(0, WINDOW));
	/** @param {keyof import('#lib/types.js').FunnelRow} key */
	const sum = (key) => recent.reduce((total, f) => total + Number(f[key]), 0);
	let ranked = $derived(sum('ranked'));

	// Where the ranked candidates went. One hue: these are magnitudes of one
	// thing, and the reason is carried by the row's own name.
	let stages = $derived.by(() => {
		const named = [
			{ label: 'Taken as entries', n: sum('taken'), note: 'an order was placed' },
			{ label: 'Already held', n: sum('already_held'), note: 'ranked again while in the book' },
			{ label: 'Already exiting', n: sum('already_exiting'), note: 'a sell is in flight, so no re-entry' },
			{ label: 'No quote', n: sum('no_quote'), note: 'the venue returned no tradable price' },
			{ label: 'No usable stop', n: sum('no_usable_stop'), note: 'ATR could not place a stop below the price' },
			{ label: 'Untradeable', n: sum('untradeable'), note: 'the venue will not open the symbol' },
			{ label: 'Below one lot', n: sum('below_one_lot'), note: 'the sized position rounded to nothing' }
		];
		// Whatever is left was eligible and simply had no slot to go into.
		const placed = named.reduce((total, s) => total + s.n, 0);
		named.splice(1, 0, {
			label: 'No free slot',
			n: Math.max(0, ranked - placed),
			note: 'eligible, but the book was full'
		});
		return named;
	});
	let widest = $derived(Math.max(1, ...stages.map((s) => s.n)));
	// Nothing taken while everything that reached sizing died there is a
	// misconfiguration wearing the costume of a quiet market.
	let starved = $derived(recent.some((f) => f.taken === 0 && f.below_one_lot > 0));
	let cashless = $derived(recent.filter((f) => f.no_cash).length);
</script>

{#if loading}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		{#each Array(4) as _, i (i)}<Card><Skeleton height="4rem" /></Card>{/each}
	</div>
{:else if !cycles.length}
	<Card>
		<EmptyState title="No cycle has recorded metrics yet"
			detail="This fills from the next run. Nothing backfills — the prices a past decision saw are gone." />
	</Card>
{:else}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		<Card>
			<Stat label="Last cycle" value={ago(cycles[0].at)} size="lg"
				hint="on the bar of {day(cycles[0].panel_last_bar)}" />
		</Card>
		<Card>
			<Stat label="Cycles on record" value={cycles.length} size="lg" hint="one a session, after the close" />
		</Card>
		<Card>
			<Stat label="Did not end ok" value={failed} size="lg"
				tone={failed ? 'text-negative' : 'text-primary'}
				hint={failed ? 'see the table below' : 'every recorded cycle finished cleanly'} />
		</Card>
		<Card>
			<Stat label="Mean duration" value="{meanSeconds.toFixed(1)} s" size="lg"
				hint="the process starts, runs once, and exits" />
		</Card>
	</div>

	{#if recent.length}
		<Card class="mt-5" title="Why candidates did not become entries"
			subtitle="Over the last {recent.length} cycles the ranking offered {ranked} candidates. This is where they went — a quiet night should be able to say why it was quiet.">
			{#snippet actions()}
				{#if starved}
					<Badge variant="negative" dot>starved by lot size</Badge>
				{:else if cashless === recent.length}
					<Badge variant="neutral">book full throughout</Badge>
				{/if}
			{/snippet}
			<div class="grid items-center gap-x-5 gap-y-3.5 grid-cols-[minmax(0,8.5rem)_minmax(0,1fr)_2.5rem]
				sm:grid-cols-[minmax(0,17rem)_minmax(0,1fr)_2.5rem]">
				{#each stages as stage (stage.label)}
					<div class="min-w-0">
						<div class="text-[length:var(--text-sm)] font-medium leading-snug text-primary">{stage.label}</div>
						<div class="hidden text-[length:var(--text-xs)] leading-snug text-muted sm:block">{stage.note}</div>
					</div>
					<div class="h-2 rounded-full bg-[var(--accent-track)]">
						{#if stage.n > 0}
							<div class="h-full rounded-full bg-[var(--accent-primary)]"
								style="width: {Math.max(1.5, (stage.n / widest) * 100)}%"></div>
						{/if}
					</div>
					<span class="text-right text-[length:var(--text-sm)] font-medium text-primary tnum">{stage.n}</span>
				{/each}
			</div>
		</Card>
	{/if}

	<Card class="mt-5" title="Cycles"
		subtitle="Every run, with the bar it decided on and how long it took" padding={false}>
		<div class="overflow-x-auto">
			<table class="tbl">
				<thead>
					<tr>
						<Th {sort} key="cycle_id" class="pin">Cycle</Th>
						<Th {sort} key="at">Ran</Th>
						<Th {sort} key="equity" num>Equity</Th>
						<Th {sort} key="drawdown" num>Drawdown</Th>
						<Th {sort} key="positions" num>Held</Th>
						<Th {sort} key="entries" num>In</Th>
						<Th {sort} key="exits" num>Out</Th>
						<Th {sort} key="submitted" num>Sent</Th>
						<Th {sort} key="panel_last_bar">Last bar</Th>
						<Th {sort} key="duration_ms" num>Took</Th>
						<Th {sort} key="outcome" num>Outcome</Th>
					</tr>
				</thead>
				<tbody>
					{#each sorted.slice(0, limit) as c (c.cycle_id)}
						<tr>
							<td class="pin mono strong">{c.cycle_id}</td>
							<td class="dim">{when(c.at)}</td>
							<td class="num">{usd(c.equity)}</td>
							<td class="num {c.drawdown > 0.05 ? 'text-negative' : ''}">{ratio(c.drawdown)}</td>
							<td class="num">{c.positions}</td>
							<td class="num dim">{c.entries}</td>
							<td class="num dim">{c.exits}</td>
							<td class="num dim">{c.submitted}</td>
							<td class="dim">{c.panel_last_bar ?? '—'}</td>
							<td class="num dim">{(c.duration_ms / 1000).toFixed(1)}s</td>
							<td class="num">
								{#if c.halted}
									<Badge variant="negative" dot>halted</Badge>
								{:else if c.outcome === 'ok'}
									<Badge variant="positive" dot>ok</Badge>
								{:else}
									<Badge variant="warning" dot>{c.outcome}</Badge>
								{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<ShowMore shown={Math.min(limit, sorted.length)} total={sorted.length} noun="cycles"
			onall={() => (limit = Infinity)} />
	</Card>
{/if}
