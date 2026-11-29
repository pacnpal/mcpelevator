<script lang="ts">
	import { errorMessage } from '#lib/api.js';
	import { exportDefinition } from '#lib/detached.js';
	import type { ServerDetail } from '#lib/types.js';

	let { server, onerror }: { server: ServerDetail; onerror: (message: string) => void } = $props();
	let busy = $state(false);

	async function download() {
		if (busy) return;
		const { id, slug } = server;
		busy = true;
		try {
			const definition = await exportDefinition(id);
			const blob = new Blob([JSON.stringify(definition, null, 2) + '\n'], { type: 'application/json' });
			const url = URL.createObjectURL(blob);
			const link = document.createElement('a');
			link.href = url;
			link.download = `${slug}.definition.json`;
			link.click();
			URL.revokeObjectURL(url);
		} catch (err) {
			onerror(errorMessage(err));
		} finally {
			busy = false;
		}
	}
</script>

<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-ink-muted)]">
	<span>Detached execution · {server.runner}</span>
	<button type="button" disabled={busy} onclick={download}
		class="underline decoration-dotted underline-offset-2 disabled:opacity-50">
		{busy ? 'Preparing definition' : 'Export definition'}
	</button>
	{#if server.missing_bindings?.length}
		<a href={`/server/${server.id}/edit`} class="underline underline-offset-2">
			Fill missing bindings ({server.missing_bindings.join(', ')})
		</a>
	{/if}
</div>
