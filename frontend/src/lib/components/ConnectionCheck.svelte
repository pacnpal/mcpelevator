<script lang="ts">
	import AccountReadiness from './AccountReadiness.svelte';
	import GroupCheckTarget from './GroupCheckTarget.svelte';
	import { errorMessage } from '#lib/api.js';
	import type { GroupInfo } from '#lib/types.js';
	import { checkConnection, type ConnectionReport } from '#lib/diagnostics.js';
	import ConnectionReportActions from './ConnectionReportActions.svelte';
	import WakeAndRecheck from './WakeAndRecheck.svelte';

	let { serverId, endpoint }: { serverId: string; endpoint: string | null } = $props();
	let report = $state<ConnectionReport | null>(null);
	let busy = $state(false);
	let error = $state('');
	let group = $state<GroupInfo | null>(null);
	let revision = $state('2026-07-28');
	function selectTarget(selected: GroupInfo | null, protocol: string) {
		group = selected;
		revision = protocol;
		report = null;
		error = '';
	}
	async function check() {
		if (busy) return;
		busy = true;
		report = null;
		error = '';
		try {
			report = await checkConnection(serverId, group?.name, revision);
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<section aria-label="Connection diagnosis" class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="text-sm font-semibold">Connection diagnosis</h2>
		<button class="rounded border border-[var(--color-line)] px-3 py-1.5 text-sm disabled:opacity-60"
			disabled={busy} onclick={check}>{busy ? 'Checking…' : 'Check connection'}</button>
	</div>
	<GroupCheckTarget {group} {revision} disabled={busy} onchange={selectTarget} />
	{#if error}
		<p role="alert" class="text-sm">{error}</p>
	{/if}
	{#if report}
		<p role="status" class="break-words text-sm">
			Checked <code>{report.route}</code> from the {report.probe_location} at
			<time datetime={report.checked_at}>{new Date(report.checked_at).toLocaleString()}</time>.
		</p>
		<p class="text-xs text-[var(--color-ink-muted)]">
			Control role {report.caller_role} · Route credential {report.route_credential}
			{#if report.protocol_revision} · MCP {report.protocol_revision}{/if}
			{#if report.generation} · Run <code>{report.generation}</code>{/if}
		</p>
		{#if !group && report.readiness}
			<AccountReadiness {serverId} {report} onverified={(checked, result) => {
				if (checked === report && report.readiness) report.readiness = { build: report.readiness.build, ...result };
			}} />
		{/if}
		<ol class="divide-y divide-[var(--color-line)] text-sm">
			{#each report.stages as stage (stage.stage)}
				<li class="py-2">
					<strong class="capitalize">{stage.stage}</strong> · {stage.status} · {stage.elapsed_ms} ms
					<p>{stage.evidence} {stage.remedy ?? ''}</p>
					<code class="text-xs text-[var(--color-ink-muted)]">{stage.reason}</code>
				</li>
			{/each}
		</ol>
		<ConnectionReportActions {report} endpoint={group?.url ?? endpoint} />
		{#if !group && report.can_wake}
			<WakeAndRecheck {serverId} bind:busy onreport={(result) => (report = result)} />
		{/if}
	{/if}
</section>
