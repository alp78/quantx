<!--
  EmptyState — says WHY there is nothing, not just that there is nothing.

  "No trade has closed yet" and "this is broken" look identical on a blank
  panel, and only one of them needs you to do something.
-->
<script>
	/** @type {{title?: string, detail?: string, class?: string}} */
	let { title = 'Nothing here yet', detail = '', class: className = '' } = $props();
</script>

<div class="flex flex-col items-center justify-center gap-1 py-10 text-center {className}">
	<p class="text-[13px] text-secondary">{title}</p>
	{#if detail}
		<p class="text-[11px] text-muted max-w-md">{detail}</p>
	{/if}
</div>
