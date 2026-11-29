<script lang="ts">
	import RecentOutcomes from './RecentOutcomes.svelte';
	import { errorMessage, request } from '#lib/api.js';
	import type { UsageServerRow } from '#lib/types.js';

	interface Hour {
		hour: string;
		route: string;
		tool: string | null;
		counts: Record<string, number>;
		attempts: number;
		confirmed: number;
		failures: number;
		p50_ms: number | null;
		p95_ms: number | null;
		activation_p95_ms: number | null;
	}
	let { servers, days }: { servers: UsageServerRow[]; days: number } = $props();
	let selected = $state('');
	const server = $derived(servers.find((s) => s.server_id === selected) ?? servers[0]);
	interface Report { hours: Hour[]; summary: Hour[]; window_days: number; dropped: number; history_available: boolean }
	let report = $state<Report | null>(null);
	let byTool = $state(false);
	let error = $state('');
	const routes: Record<string, string> = {
		direct: 'Direct MCP', rest: 'REST', group: 'Group MCP',
		verification: 'Operator verification', health: 'Health check'
	};
	const labels: Record<string, string> = {
		complete: 'Completed', tool_error: 'Tool error', protocol_error: 'Protocol error',
		unknown: 'Unknown', input_required: 'Input required', accepted: 'Async accepted',
		refused: 'Refused before dispatch', deadline: 'Deadline', transport_failure: 'Transport failure',
		cancelled: 'Cancelled', cancellation_requested: 'Cancellation requested',
		uninspected: 'Uninspected POST', dropped_call: 'Dropped call observation', dropped_post: 'Dropped POST observation'
	};
	$effect(() => {
		const controller = new AbortController();
		report = null;
		error = '';
		if (server) {
			const query = new URLSearchParams({ server_id: server.server_id, days: String(days) });
			request<Report>(`/usage/outcomes?${query}`, { signal: controller.signal })
				.then((value) => { if (!controller.signal.aborted) report = value; })
				.catch((err) => { if (!controller.signal.aborted) error = errorMessage(err); });
		}
		return () => controller.abort();
	});
	const duration = (ms: number | null) => ms == null ? '—' : `${ms} ms`;
</script>

<section class="rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="font-medium">Tool outcomes</h2>
		{#if servers.length}
			<label class="text-xs">Server
				<select class="rounded border border-[var(--color-line)] bg-[var(--color-surface-2)] p-1"
					value={server?.server_id} onchange={(e) => selected = e.currentTarget.value}>
					{#each servers as item (item.server_id)}
						<option value={item.server_id}>{item.name}</option>
					{/each}
				</select>
			</label>
		{/if}
	</div>
	{#if error}
		<p role="alert">{error}</p>
	{:else if !server || (report && !report.summary.length)}
		<p class="mt-2 text-xs">No observations in this window.</p>
	{:else if !report}
		<p class="mt-2 text-xs">Loading outcomes…</p>
	{:else}
		<div class="mt-3 flex items-center justify-between text-xs">
			<span>Last {report.window_days * 24} hourly buckets</span>
			<label><input type="checkbox" bind:checked={byTool} /> By tool</label>
		</div>
		<div class="mt-3 overflow-x-auto">
			<table class="w-full text-left text-xs">
				<thead><tr><th>Hour (UTC)</th><th>Route</th>{#if byTool}<th>Tool</th>{/if}<th>Confirmed / attempts</th><th>Failures</th><th>Outcomes</th><th>Duration p50 / p95</th><th>Activation wait p95</th></tr></thead>
				<tbody>
					{#each (byTool ? report.hours : report.summary) as row}
						<tr class="border-t border-[var(--color-line)]">
							<td class="whitespace-nowrap py-2 pr-2">{row.hour.slice(0, 13).replace('T', ' ')}:00</td>
							<td>{routes[row.route] ?? 'Direct MCP'}</td>
							{#if byTool}<td>{row.tool ?? '—'}</td>{/if}<td>{row.confirmed} / {row.attempts}</td><td>{row.failures}</td>
							<td>{Object.entries(row.counts).map(([kind, n]) => `${labels[kind] ?? kind} (${n})`).join(', ')}</td>
							<td>{duration(row.p50_ms)} / {duration(row.p95_ms)}</td>
							<td>{duration(row.activation_p95_ms)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
		<p class="mt-2 text-xs text-[var(--color-ink-dim)]">Attempts count individual tool calls. Confirmed counts matching terminal replies. Duration includes the observed wait for the reply. For group calls, timing begins at member dispatch. Percentiles are histogram upper bounds.</p>
	{/if}
	{#if report && !report.history_available}
		<p role="alert" class="mt-2 text-xs">Stored outcome history is unavailable. Only pending loss counts are shown.</p>
	{/if}
	{#if report?.dropped}
		<p role="status" class="mt-2 text-xs">Dropped observations in this window: {report.dropped}. Coverage is incomplete.</p>
	{/if}
	{#if server}
		{#key server.server_id}
			<RecentOutcomes serverId={server.server_id} {labels} />
		{/key}
	{/if}
</section>
