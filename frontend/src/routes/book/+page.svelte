<!--
  Book — what is held, how the money is spread, and which stops are closest.

  All three are questions about the book as a whole rather than about one
  position, which is why they share a page. It is the page to open first on an
  ordinary day: it is the only one that says what might happen tomorrow.
-->
<script>
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import { api } from '#lib/api.js';
	import { money, usd, usdSigned, ratio, signedRatio, units, ticker, tone } from '#lib/format.js';
	import { createSort } from '#lib/sort.svelte.js';
	import Card from '#lib/components/ui/Card.svelte';
	import Stat from '#lib/components/ui/Stat.svelte';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Th from '#lib/components/ui/Th.svelte';
	import StopRoom from '#lib/components/ui/StopRoom.svelte';
	import SegmentedBar from '#lib/components/ui/SegmentedBar.svelte';
	import EmptyState from '#lib/components/ui/EmptyState.svelte';
	import Skeleton from '#lib/components/ui/Skeleton.svelte';

	let book = $state(/** @type {import('#lib/types.js').Book|null} */ (null));
	/** @type {import('#lib/types.js').PositionRow[]} */
	let held = $state([]);
	let loading = $state(true);

	const NEAR = 0.03;
	const sort = createSort('stop_room', 'asc');

	onMount(async () => {
		[book, held] = await Promise.all([
			api.book().catch(() => null),
			api.positions().catch(() => [])
		]);
		loading = false;
	});

	// The book endpoint carries marks and P/L; the journal carries how long each
	// has been held. Joined here rather than in a third endpoint.
	let days = $derived(new Map(held.map((p) => [p.symbol, p.days_held])));
	let rows = $derived(
		(book?.positions ?? []).map((p) => ({
			...p,
			days_held: days.get(p.symbol) ?? null,
			return_pct: p.price && p.entry_price ? p.price / p.entry_price - 1 : null
		}))
	);
	let sorted = $derived(sort.apply(rows));
	let unrealised = $derived(rows.reduce((sum, p) => sum + (p.unrealised ?? 0), 0));
	let cash = $derived(Math.max(0, book?.cash ?? 0));
	let whole = $derived((book?.invested ?? 0) + cash);
	let nearCount = $derived(rows.filter((p) => p.stop_room !== null && p.stop_room < NEAR).length);
</script>

{#if loading}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		{#each Array(4) as _, i (i)}<Card><Skeleton height="4rem" /></Card>{/each}
	</div>
{:else if !rows.length}
	<Card>
		<EmptyState title="Nothing held"
			detail="The system is in cash. Entries need a symbol above its 200-day average, inside the
				volatility band, and a free slot — on a quiet tape that can take a while." />
	</Card>
{:else if book}
	<div class="grid gap-5 sm:grid-cols-2 min-[74rem]:grid-cols-4">
		<Card>
			<Stat label="Invested" value={usd(book.invested)} size="lg"
				hint={whole ? `${ratio(book.invested / whole, 0)} of the account` : ''} />
		</Card>
		<Card>
			<Stat label="Cash" value={usd(book.cash)} size="lg"
				hint={whole ? `${ratio(cash / whole, 0)} of the account` : ''} />
		</Card>
		<Card>
			<Stat label="Unrealised P/L" value={usdSigned(unrealised)} size="lg" tone={tone(unrealised)}
				hint="at the last cycle's marks" />
		</Card>
		<Card>
			<Stat label="Positions" value={rows.length} size="lg"
				hint={nearCount
					? `${nearCount} within ${ratio(NEAR, 0)} of ${nearCount === 1 ? 'its' : 'their'} stop`
					: `none within ${ratio(NEAR, 0)} of a stop`} />
		</Card>
	</div>

	<div class="mt-5 grid gap-5 lg:grid-cols-3">
		<Card class="lg:col-span-2" title="Room to each stop"
			subtitle="Distance from the last mark down to the stop, tightest first. Inside the flagged line, one ordinary down day is enough.">
			<StopRoom rows={rows.map((p) => ({ symbol: p.symbol, room: p.stop_room }))} threshold={NEAR} />
		</Card>

		<Card title="Invested against cash" subtitle="How much of the account is at work">
			<SegmentedBar
				parts={[
					{ label: 'Invested', value: book.invested, color: 'var(--series-1)' },
					{ label: 'Cash', value: cash, color: 'var(--border-strong)' }
				]}
			/>
			<dl class="m-0 mt-4 flex flex-col gap-3">
				{#each [{ label: 'Invested', value: book.invested, color: 'var(--series-1)' }, { label: 'Cash', value: cash, color: 'var(--border-strong)' }] as part (part.label)}
					<div class="flex items-center gap-2.5">
						<i class="h-2.5 w-2.5 shrink-0 rounded-[3px]" style="background: {part.color}"></i>
						<dt class="flex-1 text-[length:var(--text-sm)] text-secondary">{part.label}</dt>
						<dd class="m-0 text-[length:var(--text-sm)] font-medium text-primary tnum">{usd(part.value)}</dd>
						<dd class="m-0 w-10 text-right text-[length:var(--text-sm)] text-muted tnum">
							{whole ? ratio(part.value / whole, 0) : '—'}
						</dd>
					</div>
				{/each}
			</dl>
			<p class="m-0 mt-4 text-[length:var(--text-sm)] leading-relaxed text-muted">
				Ten slots, each sized by risk to its stop rather than by an equal share, so the
				invested fraction moves with volatility.
			</p>
		</Card>
	</div>

	<Card class="mt-5" title="Positions" subtitle="Click a heading to sort" padding={false}>
		<div class="overflow-x-auto">
			<table class="tbl">
				<thead>
					<tr>
						<Th {sort} key="symbol" class="pin">Symbol</Th>
						<Th {sort} key="units" num>Units</Th>
						<Th {sort} key="entry_price" num>Entry</Th>
						<Th {sort} key="price" num>Last</Th>
						<Th {sort} key="stop" num>Stop</Th>
						<Th {sort} key="value" num>Value</Th>
						<Th {sort} key="unrealised" num>Unrealised</Th>
						<Th {sort} key="return_pct" num>Return</Th>
						<Th {sort} key="stop_room" num>Room</Th>
						<Th {sort} key="days_held" num>Held</Th>
					</tr>
				</thead>
				<tbody>
					{#each sorted as p (p.symbol)}
						{const near = $derived(p.stop_room !== null && p.stop_room < NEAR)}
						<tr>
							<td class="pin">
								<a class="link mono" href={resolve(`/inspect?symbol=${p.symbol}`)}>{ticker(p.symbol)}</a>
							</td>
							<td class="num dim">{units(p.units)}</td>
							<td class="num">{money(p.entry_price)}</td>
							<td class="num strong">{money(p.price)}</td>
							<td class="num">{money(p.stop)}</td>
							<td class="num">{usd(p.value)}</td>
							<td class="num {tone(p.unrealised)}">{usdSigned(p.unrealised)}</td>
							<td class="num {tone(p.return_pct)}">{signedRatio(p.return_pct)}</td>
							<td class="num">
								{#if near}
									<Badge variant="negative" dot>{ratio(p.stop_room)}</Badge>
								{:else}
									{ratio(p.stop_room)}
								{/if}
							</td>
							<td class="num dim">{p.days_held === null ? '—' : `${p.days_held}d`}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	</Card>
{/if}
