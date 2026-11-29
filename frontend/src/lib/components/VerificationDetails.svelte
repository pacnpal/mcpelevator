<script lang="ts">
	import type { VerifyObservation } from '#lib/diagnostics.js';

	let { observation }: { observation: VerifyObservation } = $props();
</script>

<p class="break-words text-xs text-[var(--color-ink-muted)]">
	Account checked <time datetime={observation.observed_at}>{new Date(observation.observed_at).toLocaleString()}</time>
	on <code>{observation.machine_ref}</code> using profile <code>{observation.profile_ref}</code>.
</p>
