<script lang="ts">
	import { errorMessage, request } from '#lib/api.js';

	interface Entry {
		time: string;
		tool: string;
		category: string;
		elapsed_ms: number | null;
		correlation_id: string | null;
	}
	interface History {
		failures: number;
		unknown: number;
		entries: Entry[];
	}

	let { serverId, labels }: { serverId: string; labels: Record<string, string> } = $props();
	let history = $state<History | null>(null);
	let error = $state('');
	$effect(() => {
		const controller = new AbortController();
		const query = new URLSearchParams({ server_id: serverId });
		request<History>(`/usage/outcomes/recent?${query}`, { signal: controller.signal })
			.then((result) => { if (!controller.signal.aborted) history = result; })
			.catch((err) => { if (!controller.signal.aborted) error = errorMessage(err); });
		return () => controller.abort();
	});
</script>

<section class="mt-4 border-t border-[var(--color-line)] pt-3">
	<h3 class="text-sm font-medium">Recent failures and unknown outcomes</h3>
	{#if error}
		<p role="alert" class="mt-2 text-xs">{error}</p>
	{:else if !history}
		<p class="mt-2 text-xs">Loading recent outcomes…</p>
	{:else if history.entries?.length}
		<p class="my-2 text-xs">{history.failures} {history.failures === 1 ? 'failure' : 'failures'} · {history.unknown} unknown · Latest 100 within 24 hours</p>
		<div class="overflow-x-auto">
			<table class="w-full text-left text-xs">
				<thead><tr><th>Time (UTC)</th><th>Tool</th><th>Outcome</th><th>Elapsed</th><th>Correlation ID</th></tr></thead>
				<tbody>
					{#each history.entries as entry}
						<tr class="border-t border-[var(--color-line)]">
							<td class="whitespace-nowrap py-2 pr-2"><time datetime={entry.time}>{entry.time.slice(0, 19).replace('T', ' ')}</time></td>
							<td>{entry.tool}</td><td>{labels[entry.category] ?? entry.category}</td>
							<td>{entry.elapsed_ms == null ? '—' : `${entry.elapsed_ms} ms`}</td><td>{entry.correlation_id ?? '—'}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{:else}
		<p class="mt-2 text-xs">No failures or unknown outcomes in the last 24 hours.</p>
	{/if}
</section>
