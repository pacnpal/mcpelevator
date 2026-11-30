<script lang="ts">
	import type { CaseContractComparison } from '#lib/playground-cases.js';

	let { report }: { report: CaseContractComparison } = $props();

	const reasons: Record<NonNullable<CaseContractComparison['reason']>, string> = {
		no_baseline: 'No saved contract baseline. Edit and save this case to capture one.',
		expired_baseline: 'The saved contract observation expired. Edit and save this case to capture a fresh baseline.',
		route_changed: 'The saved route and current route differ.',
		caller_changed: 'The saved and current observations use different authorization contexts.',
		incomplete_discovery: 'Tool discovery did not complete. Check again after the endpoint can return every page.',
		group_exposure_unavailable: 'Group exposure could not be verified for this comparison.'
	};

	const labels: Record<string, string> = {
		name: 'Exposed name',
		description: 'Description',
		inputSchema: 'Input schema',
		outputSchema: 'Output schema',
		annotations: 'Annotations',
		aliases: 'Effective aliases',
		override: 'Tool override',
		override_status: 'Tool override status',
		availability: 'Availability in this listing',
		group_exposure: 'Tool names in mounted groups'
	};

	const statuses: Record<string, string> = {
		exposed: 'Exposed',
		absent_from_observed_route: 'Absent from this route’s listing',
		upstream_not_observed: 'Upstream tool absent from this route’s listing',
		name_not_applied: 'Configured name is inactive',
		applied: 'Applied'
	};

	const sources: Record<CaseContractComparison['changes'][number]['source'], string> = {
		'tools/list': 'MCP tools/list',
		tool_overrides: 'Server tool policy',
		group_hub: 'Group mounts and MCP tools/list'
	};

	function value(field: string, data: unknown): string {
		if (data === null) return '—';
		if (typeof data === 'string') {
			return field === 'availability' || field === 'override_status' ? statuses[data] ?? data : data;
		}
		return JSON.stringify(data, null, 2) ?? '—';
	}
</script>

{#if report.status === 'unknown'}
	<p role="status" class="text-[var(--color-ink-muted)]">
		{report.reason ? reasons[report.reason] : 'No contract comparison is available.'}
	</p>
{:else if report.status === 'unchanged'}
	<p role="status" class="text-[var(--color-ink-dim)]">Contract unchanged in this check.</p>
{:else}
	<div class="rounded-md border border-[var(--color-line)] p-2">
		<p role="status" class="font-semibold text-[var(--color-ink)]">
			{report.saved_name_available ? 'Rerun recommended' : 'Review the saved tool name before rerunning'}
		</p>
		{#if report.reason}
			<p class="text-[var(--color-ink-muted)]">{reasons[report.reason]}</p>
		{/if}
		<details class="mt-1">
			<summary class="cursor-pointer text-[var(--color-ink-muted)]">
				Contract changes for <code>{report.upstream_name}</code>
			</summary>
			{#if report.baseline && report.current}
				<p class="mt-1 text-[var(--color-ink-dim)]">
					<code>{report.current.route}</code> ·
					{new Date(report.baseline.observed_at * 1000).toLocaleString()} →
					{new Date(report.current.observed_at * 1000).toLocaleString()}
				</p>
				<p class="text-[var(--color-ink-dim)]">
					<code title={report.baseline.contract_revision}>{report.baseline.contract_revision.slice(0, 12)}</code>
					→ <code title={report.current.contract_revision}>{report.current.contract_revision.slice(0, 12)}</code>
				</p>
			{/if}
			<dl class="mt-2 grid gap-2">
				{#each report.changes as change}
					<div class="grid gap-1">
						<dt class="font-medium">
							{labels[change.field] ?? change.field} ·
							{sources[change.source]}
						</dt>
						<dd class="grid gap-2 sm:grid-cols-2">
							<div>
								<p class="text-[var(--color-ink-dim)]">Saved</p>
								<pre class="max-h-48 overflow-auto whitespace-pre-wrap break-all">{value(change.field, change.before)}</pre>
							</div>
							<div>
								<p class="text-[var(--color-ink-dim)]">Current</p>
								<pre class="max-h-48 overflow-auto whitespace-pre-wrap break-all">{value(change.field, change.after)}</pre>
							</div>
						</dd>
					</div>
				{/each}
			</dl>
		</details>
	</div>
{/if}
