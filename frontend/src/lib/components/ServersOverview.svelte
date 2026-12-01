<script lang="ts">
	import type { InstanceUsage, ServerState, ServerSummary } from '#lib/types.js';

	import OverviewSecurity from './OverviewSecurity.svelte';
	import UsageChart from './UsageChart.svelte';

	let { servers, usage, onupdated }: {
		servers: ServerSummary[];
		usage: InstanceUsage | null | undefined;
		onupdated: (server: ServerSummary) => void;
	} = $props();

	const overviewId = $props.id();
	let expanded = $state(false);

	const hours = $derived((usage?.series ?? []).map((point) => {
		const start = Date.parse(point.bucket);
		const end = start + (usage?.bucket_seconds ?? 0) * 1000;
		const onset = usage?.unhealthy_onsets?.find(({ first_at }) => {
			const at = Date.parse(first_at);
			return at >= start && at < end;
		});
		return { ...point, onset };
	}));
	const onsetBuckets = $derived(hours.filter((hour) => hour.onset).map((hour) => hour.bucket));

	function utcTime(at: string, seconds = false) {
		return new Date(at).toISOString().slice(11, seconds ? 19 : 16);
	}
	const labels: Record<ServerState, string> = {
		running: 'Running', starting: 'Starting', unhealthy: 'Unhealthy', failed: 'Failed',
		idle: 'Idle', stopping: 'Stopping', stopped: 'Stopped'
	};
	const groups = $derived.by(() => {
		const byState = new Map<ServerState, ServerSummary[]>();
		for (const server of servers) {
			const state = server.startup_status ? 'starting' : server.state;
			const group = byState.get(state);
			if (group) group.push(server);
			else byState.set(state, [server]);
		}
		return (Object.keys(labels) as ServerState[]).flatMap((state) => {
			const rows = byState.get(state);
			return rows ? [{ state, rows, color: 'var(--color-state-' + (state === 'stopping' ? 'starting' : state) + ')' }] : [];
		});
	});
</script>

{#if servers.length}
	<button
		type="button"
		aria-expanded={expanded}
		aria-controls={overviewId}
		onclick={() => (expanded = !expanded)}
		class="flex min-h-11 items-center justify-between gap-2 rounded-lg border border-line bg-surface px-3 py-2 text-left text-sm font-medium text-ink hover:border-line-strong hover:bg-surface-2 xl:hidden"
	>
		Server state, usage and security
		<svg class="size-4 shrink-0 text-ink-muted" class:rotate-180={expanded} viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
			<path d="m4 6 4 4 4-4" />
		</svg>
	</button>
{/if}
<div
	id={overviewId}
	aria-label="Servers overview"
	role="region"
	class={['overview items-start gap-3 xl:grid xl:grid-cols-3', expanded || !servers.length ? 'grid' : 'hidden']}
>
	<section aria-labelledby="overview-states">
		<h2 id="overview-states">Servers by state</h2>
		{#if servers.length}
			<div aria-hidden="true" class="my-3 flex h-2 overflow-hidden rounded-full">
				{#each groups as group (group.state)}
					<span style:background={group.color} style:flex-grow={group.rows.length}></span>
				{/each}
			</div>
			{#each groups as group (group.state)}
				<details>
					<summary class="cursor-pointer rounded py-0.5">
						<span aria-hidden="true" class="mr-1.5 inline-block size-2 rounded-sm" style:background={group.color}></span>{labels[group.state]}
						<strong class="float-right tabular-nums">{group.rows.length}</strong>
					</summary>
					<ul class="max-h-36 space-y-1 overflow-auto py-1 pl-4">
						{#each group.rows as row (row.id)}
							<li><a href={'/server/' + encodeURIComponent(row.id)} class="break-words text-accent underline">{row.name}</a></li>
						{/each}
					</ul>
				</details>
			{/each}
		{:else}
			<p>No servers yet.</p>
		{/if}
	</section>

	<section aria-labelledby="overview-calls">
		<h2 id="overview-calls">Tool calls over 24h</h2>
		{#if usage === undefined}
			<p>Loading usage…</p>
		{:else if !usage?.series}
			<p>Usage unavailable.</p>
		{:else}
			<p class="mt-1 font-semibold text-ink">{usage.tool_calls} {usage.tool_calls === 1 ? 'call' : 'calls'}</p>
			{#if hours.length}
				<div class="mt-3 border-b border-line-strong">
					<UsageChart series={usage.series} bucketSeconds={usage.bucket_seconds} timeZone="UTC" callsOnly {onsetBuckets} axis={false} height="h-16" />
				</div>
				<div class="flex justify-between pt-1 text-xs"><span>{utcTime(hours[0].bucket)} UTC</span><span>{utcTime(hours[hours.length - 1].bucket)} UTC</span></div>
			{/if}
			{#if !usage.unhealthy_onsets}
				<p class="mt-2">Health history unavailable.</p>
			{:else if !usage.unhealthy_onsets.length}
				<p class="mt-2">No recorded unhealthy onsets.</p>
			{:else}
				<p class="mt-2 text-state-unhealthy">┆ Unhealthy onset</p>
			{/if}
			{#if hours.length}
				<details class="mt-2">
					<summary class="cursor-pointer text-accent">Hourly details</summary>
					<div class="mt-2 max-h-48 overflow-auto">
						<table class="w-full text-left text-xs">
							<caption class="sr-only">Hourly tool calls and recorded unhealthy transitions in UTC</caption>
							<thead><tr><th>Hour (UTC)</th><th>Calls</th><th>Unhealthy onsets</th></tr></thead>
							<tbody>
								{#each hours as hour (hour.bucket)}
									<tr>
										<td>{utcTime(hour.bucket)}</td><td>{hour.calls}</td>
										<td>{#if hour.onset}{hour.onset.count} · first at {utcTime(hour.onset.first_at, true)}{:else if usage.unhealthy_onsets}0{:else}—{/if}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</details>
			{/if}
		{/if}
	</section>

	<section aria-labelledby="overview-security">
		<h2 id="overview-security">Security posture</h2>
		<OverviewSecurity {servers} {onupdated} />
	</section>
</div>

<style>
	.overview section {
		min-width: 0;
		padding: 1rem;
		border: 1px solid var(--color-line);
		border-radius: var(--radius-card);
		background: var(--color-surface);
		font-size: 0.8125rem;
		color: var(--color-ink-muted);
	}
	h2 { font-size: 0.9375rem; font-weight: 650; color: var(--color-ink); }
</style>
