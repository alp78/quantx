<!--
  Logo — the QuantX mark: a ring, and a tail that is a rising step.

  The step is the trailing stop, which is the one mechanism the whole system
  turns on: it moves up with the price and never back down. The ring takes the
  ink of whatever it sits on (currentColor); the step is always the accent.
-->
<script>
	/** @type {{size?: number, class?: string}} */
	let { size = 28, class: className = '' } = $props();
	// Unique per instance: two marks on one page must not share a mask id.
	const id = `qk-${Math.random().toString(36).slice(2, 8)}`;
</script>

<svg width={size} height={size} viewBox="0 0 64 64" class={className} role="img" aria-label="QuantX">
	<mask {id} maskUnits="userSpaceOnUse" x="0" y="0" width="64" height="64">
		<rect width="64" height="64" fill="#fff" />
		<path d="M33 51H45V39H59" fill="none" stroke="#000" stroke-width="15.5"
			stroke-linecap="round" stroke-linejoin="round" />
	</mask>
	<circle cx="28" cy="32" r="19" fill="none" stroke="currentColor" stroke-width="9" mask="url(#{id})" />
	<path d="M33 51H45V39H57" fill="none" stroke="var(--accent-primary)" stroke-width="8"
		stroke-linecap="round" stroke-linejoin="round" />
</svg>
