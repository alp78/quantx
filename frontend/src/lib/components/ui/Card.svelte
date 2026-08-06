<!-- Card — surface container. Elevation is tonal, not a shadow. -->
<script>
	/** @type {{title?: string, subtitle?: string, padding?: boolean, fill?: boolean,
	 *   class?: string, actions?: import('svelte').Snippet, children: import('svelte').Snippet}} */
	let {
		title = '',
		subtitle = '',
		padding = true,
		fill = false,
		class: className = '',
		/** @type {import('svelte').Snippet|undefined} */
		actions = undefined,
		children
	} = $props();
</script>

<section
	class="rounded-[var(--radius-lg)] bg-surface-1 border border-border-default overflow-hidden
		{fill ? 'h-full flex flex-col' : ''} {className}"
>
	{#if title || actions}
		<header
			class="flex items-center gap-3 px-[var(--space-xl)] pt-[var(--space-lg)]
				{padding ? '' : 'pb-[var(--space-lg)]'}"
		>
			<div class="min-w-0">
				{#if title}
					<h2 class="text-[13px] font-semibold text-primary truncate">{title}</h2>
				{/if}
				{#if subtitle}
					<p class="text-[11px] text-muted mt-0.5">{subtitle}</p>
				{/if}
			</div>
			{#if actions}
				<div class="ml-auto shrink-0">{@render actions()}</div>
			{/if}
		</header>
	{/if}
	<div class="{padding ? 'p-[var(--space-xl)]' : ''} {fill ? 'flex-1 min-h-0' : ''}">
		{@render children()}
	</div>
</section>
