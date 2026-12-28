<script>
	import '@fontsource-variable/geist';
	import '@fontsource-variable/geist-mono';
	import '#lib/styles/global.css';
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { api } from '#lib/api.js';
	import { restore, toggle, current } from '#lib/theme.js';
	import { usd, ratio } from '#lib/format.js';
	import Badge from '#lib/components/ui/Badge.svelte';
	import Logo from '#lib/components/brand/Logo.svelte';
	import LayoutDashboard from 'lucide-svelte/icons/layout-dashboard';
	import Sparkles from 'lucide-svelte/icons/sparkles';
	import Layers from 'lucide-svelte/icons/layers';
	import ChartCandlestick from 'lucide-svelte/icons/chart-candlestick';
	import ArrowLeftRight from 'lucide-svelte/icons/arrow-left-right';
	import Gauge from 'lucide-svelte/icons/gauge';
	import Activity from 'lucide-svelte/icons/activity';
	import Sun from 'lucide-svelte/icons/sun';
	import Moon from 'lucide-svelte/icons/moon';
	import CircleCheck from 'lucide-svelte/icons/circle-check';
	import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
	import FlaskConical from 'lucide-svelte/icons/flask-conical';
	import ExternalLink from 'lucide-svelte/icons/external-link';

	let { children } = $props();

	let summary = $state(/** @type {import('#lib/types.js').Summary|null} */ (null));
	let stale = $state(false);
	let theme = $state('dark');

	// Each page answers one question, and says which in the top bar. A nav label
	// alone ("Book") names a place; the question says why you would go there.
	// `id` is the route, `to` is where a link to it points: the app is mounted
	// under /app, and `resolve` is what knows that.
	const nav = [
		{ id: '/', to: resolve('/'), label: 'Overview', icon: LayoutDashboard, asks: 'Does today need you?' },
		{ id: '/picks', to: resolve('/picks'), label: 'Picks', icon: Sparkles, asks: 'What did you choose, and what does Claude suggest?' },
		{ id: '/book', to: resolve('/book'), label: 'Book', icon: Layers, asks: 'What is held, and how close is each stop?' },
		{ id: '/inspect', to: resolve('/inspect'), label: 'Inspect', icon: ChartCandlestick, asks: 'Why does the system hold this?' },
		{ id: '/trades', to: resolve('/trades'), label: 'Trades', icon: ArrowLeftRight, asks: 'How did the closed trades end?' },
		{ id: '/execution', to: resolve('/execution'), label: 'Execution', icon: Gauge, asks: 'What did each fill cost against the plan?' },
		{ id: '/system', to: resolve('/system'), label: 'System', icon: Activity, asks: 'Did every cycle run, and what did it decide?' }
	];

	async function poll() {
		try {
			summary = await api.summary(true);
			stale = false;
		} catch {
			// A failed poll must LOOK failed. Holding the last good numbers on
			// screen with no warning is how a dead dashboard passes for a
			// healthy one.
			stale = true;
		}
	}

	onMount(() => {
		restore();
		theme = current();
		poll();
		const id = setInterval(poll, 30_000);
		return () => clearInterval(id);
	});

	function flip() {
		toggle();
		theme = current();
	}

	// The route id, not the pathname: it is the same string whether or not the
	// app is mounted under a prefix, so nothing here has to know about /app.
	let active = $derived(page.route.id ?? '/');
	let here = $derived(nav.find((item) => item.id === active) ?? nav[0]);
	let needs = $derived(summary?.problems?.length ?? 0);
</script>

<svelte:head>
	<title>{here.label} · QuantX</title>
</svelte:head>

<div class="flex min-h-screen">
	<!-- ── Sidebar (desktop) ─────────────────────────────────────────── -->
	<aside
		class="sticky top-0 hidden h-screen w-[var(--sidebar-width)] shrink-0 flex-col border-r
			border-border-subtle bg-surface-1 lg:flex"
	>
		<a href={resolve('/')} class="flex h-[var(--topbar-height)] items-center gap-2.5 px-5 text-primary no-underline">
			<Logo size={30} />
			<span class="text-[19px] font-semibold tracking-[-0.03em]">Quant<span class="text-accent">X</span></span>
		</a>

		<nav class="flex flex-col gap-0.5 px-3 pt-3" aria-label="Pages">
			{#each nav as item (item.id)}
				{const on = $derived(active === item.id)}
				<a
					href={item.to}
					aria-current={on ? 'page' : undefined}
					class="group flex items-center gap-3 rounded-[var(--radius-md)] px-3 py-2
						text-[length:var(--text-base)] font-medium no-underline transition-colors
						{on
							? 'bg-[var(--accent-bg)] text-primary'
							: 'text-secondary hover:bg-surface-2 hover:text-primary'}"
				>
					<item.icon
						size={18}
						strokeWidth={on ? 2.1 : 1.8}
						class={on ? 'text-accent' : 'text-muted group-hover:text-secondary'}
					/>
					{item.label}
				</a>
			{/each}
		</nav>

		<div class="mt-auto flex flex-col gap-4 border-t border-border-subtle p-5">
			{#if summary}
				<div class="flex flex-col gap-1">
					<span class="label">Account equity</span>
					<span class="text-[22px] font-semibold leading-tight tracking-[-0.02em] text-primary">
						{usd(summary.equity)}
					</span>
					<span class="text-[length:var(--text-xs)] text-muted tnum">
						{ratio(summary.drawdown)} below peak · {summary.positions} held
					</span>
				</div>
			{/if}
			<div class="flex items-center justify-between">
				<a
					href="/"
					class="flex items-center gap-1.5 text-[length:var(--text-xs)] text-muted no-underline
						hover:text-secondary"
					title="The server-rendered pages: research runs, raw journal state"
				>
					Classic pages <ExternalLink size={12} />
				</a>
				<button
					onclick={flip}
					aria-label="Switch to {theme === 'dark' ? 'light' : 'dark'} theme"
					title="Switch to {theme === 'dark' ? 'light' : 'dark'} theme"
					class="grid h-8 w-8 cursor-pointer place-items-center rounded-[var(--radius-md)] border
						border-border-default bg-transparent text-muted transition-colors
						hover:border-border-strong hover:text-primary"
				>
					{#if theme === 'dark'}<Sun size={16} />{:else}<Moon size={16} />{/if}
				</button>
			</div>
		</div>
	</aside>

	<div class="flex min-w-0 flex-1 flex-col">
		<!-- ── Top bar ───────────────────────────────────────────────── -->
		<header
			class="sticky top-0 z-[var(--z-sticky)] flex h-[var(--topbar-height)] items-center gap-3
				border-b border-border-subtle bg-surface-0/85 px-4 backdrop-blur-md sm:px-6 lg:px-8"
		>
			<a href={resolve('/')} class="flex items-center text-primary lg:hidden" aria-label="QuantX — overview">
				<Logo size={28} />
			</a>
			<div class="min-w-0">
				<h1 class="truncate text-[17px] font-semibold leading-tight tracking-[-0.02em] text-primary">
					{here.label}
				</h1>
				<p class="hidden truncate text-[length:var(--text-xs)] leading-tight text-muted sm:block">
					{here.asks}
				</p>
			</div>

			<div class="ml-auto flex shrink-0 items-center gap-2">
				{#if summary?.demo}
					<Badge variant="warning"><FlaskConical size={13} /> Demo data</Badge>
				{:else if summary?.venue}
					<Badge variant="neutral" class="hidden sm:inline-flex">{summary.venue}</Badge>
				{/if}
				{#if stale}
					<Badge variant="warning"><TriangleAlert size={13} /> Lost contact</Badge>
				{:else if summary}
					{#if summary.ok}
						<Badge variant="positive"><CircleCheck size={13} /> All clear</Badge>
					{:else}
						<Badge variant="negative">
							<TriangleAlert size={13} />
							{needs} need{needs === 1 ? 's' : ''} attention
						</Badge>
					{/if}
				{/if}
				<button
					onclick={flip}
					aria-label="Switch to {theme === 'dark' ? 'light' : 'dark'} theme"
					class="grid h-8 w-8 cursor-pointer place-items-center rounded-[var(--radius-md)] border
						border-border-default bg-transparent text-muted lg:hidden"
				>
					{#if theme === 'dark'}<Sun size={16} />{:else}<Moon size={16} />{/if}
				</button>
			</div>
		</header>

		{#if stale}
			<div class="border-b border-[var(--color-warning)] bg-[var(--color-warning-bg)] px-4 py-2.5 sm:px-6 lg:px-8">
				<p class="m-0 text-[length:var(--text-sm)] text-warning">
					The dashboard cannot reach its server, so the numbers below are the last ones it saw
					and may be out of date.
				</p>
			</div>
		{:else if summary && !summary.ok && needs}
			<div
				class="border-b border-[var(--color-negative)] bg-[var(--color-negative-bg)] px-4 py-2.5
					sm:px-6 lg:px-8"
				role="alert"
			>
				<ul class="m-0 list-disc pl-4 text-[length:var(--text-sm)] text-negative">
					{#each summary.problems as problem (problem)}<li>{problem}</li>{/each}
				</ul>
			</div>
		{/if}

		<main
			class="mx-auto w-full max-w-[var(--content-max)] flex-1 px-4 pb-[calc(var(--tabbar-height)+24px)]
				pt-5 sm:px-6 lg:px-8 lg:pb-10 lg:pt-7"
		>
			{@render children()}
		</main>
	</div>

	<!-- ── Tab bar (phone and tablet) ────────────────────────────────── -->
	<nav
		class="fixed inset-x-0 bottom-0 z-[var(--z-sticky)] flex h-[var(--tabbar-height)] border-t
			border-border-subtle bg-surface-1/95 pb-[env(safe-area-inset-bottom)] backdrop-blur-md lg:hidden"
		aria-label="Pages"
	>
		{#each nav as item (item.id)}
			{const on = $derived(active === item.id)}
			<a
				href={item.to}
				aria-current={on ? 'page' : undefined}
				class="flex min-w-0 flex-1 flex-col items-center justify-center gap-1 no-underline
					{on ? 'text-accent' : 'text-muted'}"
			>
				<item.icon size={20} strokeWidth={on ? 2.1 : 1.8} />
				<span class="max-w-full truncate px-0.5 text-[11px] font-medium leading-none {on ? 'text-primary' : ''}">
					{item.label}
				</span>
			</a>
		{/each}
	</nav>
</div>
