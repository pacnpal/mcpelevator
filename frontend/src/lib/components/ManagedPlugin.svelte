<script lang="ts">
	import { request } from '#lib/api.js';
	import { disablePackage, pluginPath, pluginPost, type Managed, type PluginReview, type RecoveryReport } from '#lib/plugins.js';

	let { item, report, rows, busy, update }: { item: Managed; report: RecoveryReport; rows: PluginReview[];
		busy: boolean; update: (action: () => Promise<void>) => Promise<void> } = $props();
	let active = $derived(item.selected ? item.releases[item.selected] : undefined);
	let current = $derived(rows.find(r => r.namespace + '/' + r.name === item.id));
	let bindings = $derived(report.packages.find(p => p.id === item.id)?.servers ?? []);
	let approvals = $derived(Object.values(item.releases).filter(r => r.approved_before || r.digest === item.staged));
	let removing = $state(false);
	const button = 'rounded border border-[var(--color-line)] px-3 py-1.5 disabled:opacity-50';
</script>

<article class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm">
	<h3 class="font-medium">{item.id}</h3>
	{#if item.mount_conflict}<p role="alert">The operator mount also contains this ID. Resolve the conflict before approving a release.</p>{/if}
	{#if active}
		<p>Selected {active.version} · {current?.enabled ? 'Approved' : 'Disabled or unavailable'}</p>
		{#if current?.enabled}<button class={button} disabled={busy} onclick={() => update(() => disablePackage(item.id))}>Disable</button>{/if}
	{/if}
	{#each item.updates ?? [] as notice}
		<p>Update available · {notice.release.tag} · {notice.source}
			<button class={button} disabled={busy || report.recovery_mode} onclick={() => update(() => pluginPost('/stage', {
				registry: notice.source, url: notice.release.repository, id: item.id, tag: notice.release.tag, digest: notice.release.digest
			}))}>Stage update</button>
		</p>
	{/each}
	{#each approvals as release (release.digest)}
		<div class="space-y-1 rounded border border-[var(--color-line)] p-3">
			<strong>{release.tag} · {item.staged === release.digest ? 'Staged for review' : active?.digest === release.digest ? 'Selected release' : 'Retained for rollback'}</strong>
			<p>Publisher <a class="underline" href={'https://github.com/' + release.repository + '/releases/tag/' + release.tag}>{release.repository}</a></p>
			{#each Object.values(release.sources) as source}
				<p>{source.reviewed_by ? 'Reviewed by ' + source.reviewed_by + ' · ' + source.repository : 'Direct from publisher'}</p>
			{/each}
			{#each Object.entries(release.also_listed ?? {}) as [registry, reviewer]}
				<p>Also listed by {registry} · Reviewed by {reviewer}</p>
			{/each}
			<p class="break-all">SHA-256 <code>{release.digest}</code></p>
			<p>{release.contributions.join(', ')} · Host API {release.host_api}</p>
			<p>{release.runtime === 'static' ? 'Static package' : release.runtime + ' · runs code with the gateway’s OS identity'}</p>
			<p>Requested grants · {release.grants.join(', ') || 'None'}</p>
			{#if active && active.digest !== release.digest}
				<p>Grants added · {release.grants.filter(g => !active!.grants.includes(g)).join(', ') || 'None'}</p>
				<p>Grants removed · {active.grants.filter(g => !release.grants.includes(g)).join(', ') || 'None'}</p>
				{#if active.runtime !== release.runtime}<p>Runtime changes from {active.runtime} to {release.runtime}.</p>{/if}
			{/if}
			<p>Dependencies · {Object.keys(release.dependencies).length ? '' : 'None'}</p>
			{#each Object.entries(release.dependencies) as [id, version]}
				<p>{id} @ {version} · {rows.some(r => r.namespace + '/' + r.name === id && r.version === version && r.enabled) ? 'Approved' : 'Requires local approval'}</p>
			{/each}
			<p>Affected Servers · {bindings.length ? bindings.map(s => s.name + ' (' + s.kind + ')').join(', ') : 'None'}</p>
			{#if report.withdrawals?.[release.digest]}
				<p>Withdrawn · {report.withdrawals[release.digest].reason} <a class="underline" href={report.withdrawals[release.digest].advisory}>Advisory</a></p>
			{:else if active?.digest !== release.digest || !current?.enabled}
				<button class={button} disabled={busy || item.mount_conflict} onclick={() => update(() => request(pluginPath + '/' + item.id + '/approval', {
					method: 'PUT', headers: {'content-type':'application/json'},
					body: JSON.stringify({ digest: release.digest, grants: release.grants, revision: item.revision })
				}))}>{release.approved_before && active?.digest !== release.digest ? 'Approve rollback' : report.recovery_mode ? 'Approve for next normal boot' : 'Approve and enable'}</button>
			{/if}
		</div>
	{/each}
	{#if item.dependents.length}<p>Dependent packages · {item.dependents.join(', ')}</p>{/if}
	{#if removing}
		<p>Remove all locally retained releases of {item.id}?</p>
		<button class={button} disabled={busy} onclick={() => update(() => request(pluginPath + '/' + item.id + '/managed?revision=' + item.revision, {method:'DELETE'}))}>Confirm removal</button>
		<button class={button} onclick={() => removing = false}>Cancel</button>
	{:else}
		<button class={button} disabled={busy || !!bindings.length || !!item.dependents.length} onclick={() => removing = true}>Remove package</button>
	{/if}
</article>
