<!--
  EmptyState — says WHY there is nothing, not just that there is nothing.

  "No trade has closed yet" and "this is broken" look identical on a blank
  panel, and only one of them needs you to do something.
-->
<script>
	/** @type {{title?: string, detail?: string, class?: string}} */
	let { title = 'Nothing here yet', detail = '', class: className = '' } = $props();
</script>

<div class="flex flex-col items-center justify-center gap-1.5 px-6 py-12 text-center {className}">
	<p class="text-[length:var(--text-base)] font-medium text-secondary">{title}</p>
	{#if detail}
		<p class="max-w-md text-[length:var(--text-sm)] leading-relaxed text-muted">{detail}</p>
	{/if}
</div>
