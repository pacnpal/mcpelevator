<script lang="ts">
	import type { Snippet } from 'svelte';
	import { revealFragment } from '#lib/revealFragment.js';
	import PluginController from './PluginController.svelte';
	import { request } from '#lib/api.js';
	import { disablePackage, pluginPath, pluginPost, type Managed, type PluginReview, type RecoveryReport, type UpdateOption, type UpdateCheck } from '#lib/plugins.js';

	let { item, report, rows, busy, update, checkedUpdates, children }: { children?: Snippet; item: Managed; report: RecoveryReport; rows: PluginReview[];
		checkedUpdates?: UpdateCheck['packages'][string]; busy: boolean; update: (action: () => Promise<void>) => Promise<void> } = $props();
	let active = $derived(item.selected ? item.releases[item.selected] : undefined);
	let current = $derived(rows.find(r => r.namespace + '/' + r.name === item.id));
	let bindings = $derived(report.packages.find(p => p.id === item.id)?.servers ?? []);
	let approvals = $derived(Object.values(item.releases).filter(r => r.approved_before || r.digest === item.staged));
	let removing = $state(false);
	let selectedOption = $state('');
	const optionKey = (option: UpdateOption) => (option.source ?? 'direct') + '/' + option.digest;
	let options = $derived((checkedUpdates && checkedUpdates.selected === item.selected ? checkedUpdates.options : item.updates ?? [])
		.filter(option => option.digest !== item.staged && !report.withdrawals?.[option.digest]));
	let candidate = $derived(options.find(option => optionKey(option) === selectedOption) ?? options[0]);

	function approvalLabel(version: string) {
		if (report.recovery_mode) return 'Approve for next normal boot';
		if (!active || !current?.enabled || active.version === version) return 'Approve and enable';
		return version.localeCompare(active.version, 'en', { numeric: true }) < 0 ? 'Approve rollback' : 'Approve update';
	}

	function reviewUpdate(option: UpdateOption) {
		return update(() => pluginPost('/stage', { registry: option.source, url: option.repository,
			id: item.id, tag: option.tag, ...(option.version ? {version: option.version} : {}), digest: option.digest, update_from: item.selected }));
	}
	const button = 'rounded border border-[var(--color-line)] px-3 py-1.5 disabled:opacity-50';
</script>

<article class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm">
	<h3 {@attach revealFragment} class="font-medium" id={'plugin-'+item.id} tabindex="-1">{item.id}</h3>
	{@render children?.()}
	{#if item.mount_conflict}<p role="alert">The operator mount also contains this ID. Resolve the conflict before approving a release.</p>{/if}
	{#if active}
		<p>Selected {active.version} · {current?.enabled ? 'Approved' : 'Disabled or unavailable'}</p>
	{#if candidate && !report.recovery_mode}
			<div class="flex flex-wrap items-center gap-x-3 gap-y-1">
				<strong>Newer version · {candidate.version ?? candidate.tag}</strong>
				{#if options.length > 1}
					<label>Available versions <select class="rounded border bg-[var(--color-surface)] p-1"
						value={optionKey(candidate)} onchange={event => selectedOption = event.currentTarget.value}>
						{#each options as option (optionKey(option))}
							<option value={optionKey(option)}>{option.version ?? option.tag} · {option.source ?? 'Direct from publisher'}</option>
						{/each}
					</select></label>
				{/if}
				<p class="order-last w-full text-[var(--color-ink-muted)]">{candidate.source ? candidate.source + ' · Reviewed by ' + candidate.reviewed_by : 'Direct from publisher · ' + candidate.repository}</p>
				<button class={button} disabled={busy || item.mount_conflict} onclick={() => reviewUpdate(candidate)}>Review update</button>
			</div>
		{/if}
		{#if current?.enabled}<button class={button} disabled={busy} onclick={() => update(() => disablePackage(item.id))}>Disable</button>{/if}
		{#if current?.controller && current.enabled && !report.recovery_mode}<PluginController id={item.id} />{/if}
	{/if}
	{#each approvals as release (release.digest)}
		<details class="space-y-1" open={release.digest === item.staged || !!report.withdrawals?.[release.digest]}>
			<summary class="cursor-pointer">{release.version} · {item.staged === release.digest ? 'Staged for review' : active?.digest === release.digest ? 'Selected release' : 'Retained for rollback'}</summary>
			<p>Publisher <a class="underline" href={'https://github.com/' + release.repository}>{release.repository}</a></p>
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
				}))}>{approvalLabel(release.version)}</button>
			{/if}
		</details>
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
