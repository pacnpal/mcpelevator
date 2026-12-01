<script lang="ts">
	import { revealFragment } from '#lib/revealFragment.js';
	import PluginController from './PluginController.svelte';
	import PluginSources from './PluginSources.svelte';
	import ManagedPlugin from './ManagedPlugin.svelte';
	import { onMount } from 'svelte';
	import { submit } from '#lib/publication.js';
	import { errorMessage } from '#lib/api.js';
	import { disablePackage, inventory, pluginPost, recoveryReport, setApproval, type UpdateCheck, type PluginReview, type RecoveryReport } from '#lib/plugins.js';

	let rows = $state<PluginReview[]>([]);
	let report = $state<RecoveryReport>();
	let busy = $state(true);
	let error = $state('');
	let checking = $state(false);
	let checked = $state<UpdateCheck>();
	let updateMessage = $state('');

	let installed = $derived(new Set([
		...rows.map(row => row.namespace + '/' + row.name),
		...(report?.managed ?? []).map(item => item.id)
	]));

	let recoveryDetails = $derived(new Map((report?.packages ?? [])
		.filter(item => item.servers.length || (item.approval && item.approval.digest !== item.mounted?.digest))
		.map(item => [item.id, item])));

	async function checkUpdates() {
		checking = true;
		await update(async () => { checked = await pluginPost<UpdateCheck>('/updates', {}); });
		if (!error && checked) {
			const count = Object.values(checked.packages).filter(result => result.options.length).length;
			updateMessage = count ? `${count} plugin${count === 1 ? ' has' : 's have'} a newer release.` :
				Object.keys(checked.errors).length ? 'Some update sources could not be checked.' : 'No newer releases found.';
		}
		checking = false;
	}

	async function load() {
		try {
			[rows, report] = await Promise.all([inventory(), recoveryReport()]);
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function update(action: () => Promise<void>) {
		busy = true;
		updateMessage = '';
		error = '';
		try {
			await action();
		} catch (err) {
			error = errorMessage(err);
		}
		await load();
	}

	onMount(() => { void load(); });
</script>

{#snippet recoveryInfo(id: string)}
	{@const item = recoveryDetails.get(id)}
	{#if item}
		{#if item.approval}<p class="break-all">Saved approval <code>{item.approval.digest}</code></p>{/if}
		{#if !item.mounted}<p>Package missing or unreadable.</p>{/if}
		{#each item.servers as server}
			<p class="break-all"><a class="underline" href={`/server/${encodeURIComponent(server.id)}`}>{server.name}</a>
				· {server.kind} · <code>{server.digest}</code></p>
		{/each}
		{#if item.approval && item.approval.digest !== item.mounted?.digest}
			<button class="rounded border px-3 py-1" disabled={busy} onclick={() => update(() => disablePackage(item.id))}>Disable saved approval</button>
		{/if}
	{/if}
{/snippet}

<section id="plugins" class="space-y-3 rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h1 class="text-2xl font-semibold tracking-tight text-ink">Plugins</h1>
		{#if !report?.recovery_mode && report?.managed?.some(item => item.selected)}
			<button class="rounded border border-[var(--color-line)] px-3 py-1.5 text-sm" disabled={busy}
				onclick={checkUpdates}>{checking ? 'Checking for updates…' : 'Check for updates'}</button>
		{/if}
	</div>
	{#if updateMessage}<p class="text-sm" role="status">{updateMessage}</p>{/if}
	{#each Object.entries(checked?.errors ?? {}) as [source, message]}
		<p class="text-sm" role="alert">{source} · {message}</p>
	{/each}
	{#if error}<p role="alert" class="text-sm">{error}</p>{/if}
	{#if report?.recovery_mode}
		<p class="text-sm"><strong>Plugin recovery mode.</strong> Mounted plugins are suspended. Restart with MCPE_PLUGIN_RECOVERY=false to resume approved versions.</p>
	{/if}
	{#each report?.staged_upgrades ?? [] as review (review.preview_id)}
		<div class="space-y-1 border-t border-[var(--color-line)] pt-3 text-sm">
			<p>Staged upgrade for <a class="underline" href={`/server/${encodeURIComponent(review.server_id)}`}>{review.name}</a>
				· {review.blueprint} · {review.version}</p>
			<p>Preview <code>{review.preview_id}</code></p>
			<button class="rounded border px-3 py-1" disabled={busy || report?.recovery_mode}
				onclick={() => update(() => submit<void>(review.blueprint, 'commit', { preview_id: review.preview_id }))}>Apply staged upgrade</button>
		</div>
	{/each}
	{#each recoveryDetails as [id] (id)}
		{#if !installed.has(id)}
			<div class="space-y-1 border-t border-[var(--color-line)] pt-3 text-sm">
				<h3 class="font-medium">{id}</h3>
				{@render recoveryInfo(id)}
			</div>
		{/if}
	{/each}
	{#each rows.filter(row => !report?.managed?.some(p => p.id === row.namespace + '/' + row.name)) as row (row.namespace + '/' + row.name)}
		<div class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm">
			<h3 {@attach revealFragment} class="font-medium" id={'plugin-'+row.namespace+'/'+row.name} tabindex="-1">{row.namespace}/{row.name} · {row.version}</h3>
			<p class="break-all">SHA-256 <code>{row.digest}</code></p>
			<p>Supplied by operator mount</p>
			{@render recoveryInfo(row.namespace+'/'+row.name)}
			{#if report?.withdrawals?.[row.digest]}
				{@const warning = report.withdrawals[row.digest]}
				<p role="alert">Withdrawn by {warning.source} · {warning.reason} <a class="underline" href={warning.advisory}>Advisory</a></p>
			{/if}
			<p>Requested grants · {row.grants.join(', ')}</p>
			<button class="rounded-lg border border-[var(--color-line)] px-3 py-1.5"
				disabled={busy} onclick={() => update(() => setApproval(row))}>{row.enabled ? 'Disable' : report?.recovery_mode ? 'Approve for next normal boot' : 'Approve and enable'}</button>
			{#if row.controller && row.enabled && !report?.recovery_mode}<PluginController id={row.namespace+'/'+row.name} />{/if}
		</div>
	{:else}
		{#if !error && !report?.managed?.length}
			<p class="text-sm text-[var(--color-ink-muted)]">{busy ? 'Loading plugins…' : 'No plugin packages mounted.'}</p>
		{/if}
	{/each}
	{#if report}
		{#each report.managed ?? [] as item (item.id)}
			<ManagedPlugin {item} {report} {rows} {busy} {update} checkedUpdates={checked?.packages[item.id]}>
				{@render recoveryInfo(item.id)}
			</ManagedPlugin>
		{/each}
	{/if}
	{#if !report?.recovery_mode}<PluginSources staged={load} {installed} />{/if}
</section>
