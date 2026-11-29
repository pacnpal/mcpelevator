<script lang="ts">
	import { errorMessage, request } from '#lib/api.js';
	import type { ConnectionReport } from '#lib/diagnostics.js';

	let { serverId, onreport, busy = $bindable(false) }: {
		serverId: string;
		onreport: (report: ConnectionReport) => void;
		busy?: boolean;
	} = $props();
	const disclosureId = $props.id();
	let error = $state('');

	async function wake() {
		if (busy) return;
		busy = true;
		error = '';
		try {
			const report = await request<ConnectionReport>(
				`/servers/${encodeURIComponent(serverId)}/diagnostics/wake`,
				{ method: 'POST' }
			);
			onreport(report);
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<div class="flex flex-wrap items-center gap-2 border-t border-[var(--color-line)] pt-3">
	<p id={disclosureId} class="flex-1 text-sm text-[var(--color-ink-muted)]">
		A configured Setup script runs on every Startup attempt.
	</p>
	<button
		type="button"
		class="rounded border border-[var(--color-line)] px-3 py-1.5 text-sm disabled:opacity-60"
		aria-describedby={disclosureId}
		disabled={busy}
		onclick={wake}
	>{busy ? 'Waking and rechecking…' : 'Wake and recheck'}</button>
</div>
{#if error}
	<p role="alert" class="text-sm">{error}</p>
{/if}
