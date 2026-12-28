<!-- Tabs — a segmented control. Keyboard-navigable via arrow keys. -->
<script>
	/** @type {{tabs?: {value:string,label:string}[], value?: string, onchange?: (v: string) => void,
	 *   label?: string, class?: string}} */
	let { tabs = [], value = '', onchange = () => {}, label = '', class: className = '' } = $props();

	/** @param {KeyboardEvent} event */
	function onkeydown(event) {
		const i = tabs.findIndex((/** @type {{value:string}} */ t) => t.value === value);
		if (event.key === 'ArrowRight') onchange(tabs[(i + 1) % tabs.length].value);
		else if (event.key === 'ArrowLeft') onchange(tabs[(i - 1 + tabs.length) % tabs.length].value);
		else return;
		event.preventDefault();
	}
</script>

<div
	role="tablist"
	tabindex="0"
	aria-label={label}
	{onkeydown}
	class="inline-flex gap-0.5 rounded-[var(--radius-md)] bg-surface-2 p-[3px] {className}"
>
	{#each tabs as tab (tab.value)}
		<button
			role="tab"
			tabindex="-1"
			aria-selected={tab.value === value}
			onclick={() => onchange(tab.value)}
			class="cursor-pointer rounded-[var(--radius-sm)] px-3 py-1 text-[length:var(--text-xs)]
				font-medium transition-colors
				{tab.value === value
					? 'bg-surface-1 text-primary shadow-[var(--shadow-sm)]'
					: 'text-muted hover:text-secondary'}"
		>
			{tab.label}
		</button>
	{/each}
</div>
