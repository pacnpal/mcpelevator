<script lang="ts">
	import PluginSources from './PluginSources.svelte';
	import ManagedPlugin from './ManagedPlugin.svelte';
	import { onMount } from 'svelte';
	import { submit } from '#lib/publication.js';
	import { errorMessage } from '#lib/api.js';
	import { disablePackage, inventory, recoveryReport, setApproval, type PluginReview, type RecoveryReport } from '#lib/plugins.js';

	let rows = $state<PluginReview[]>([]);
	let report = $state<RecoveryReport>();
	let busy = $state(true);
	let error = $state('');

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

<section class="space-y-3 rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
	<h2 class="font-semibold">Plugins</h2>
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
	{#each report?.packages ?? [] as item (item.id)}
		{#if item.servers.length || item.approval && item.approval.digest !== item.mounted?.digest}
			<div class="space-y-1 border-t border-[var(--color-line)] pt-3 text-sm">
				<h3 class="font-medium">{item.id}</h3>
				{#if item.approval}<p class="break-all">Saved approval <code>{item.approval.digest}</code></p>{/if}
				{#if !item.mounted}<p>Package missing or unreadable.</p>{/if}
				{#each item.servers as server}
					<p class="break-all"><a class="underline" href={`/server/${encodeURIComponent(server.id)}`}>{server.name}</a>
						· {server.kind} · <code>{server.digest}</code></p>
				{/each}
				{#if item.approval && item.approval.digest !== item.mounted?.digest}
					<button class="rounded border px-3 py-1" disabled={busy} onclick={() => update(() => disablePackage(item.id))}>Disable saved approval</button>
				{/if}
			</div>
		{/if}
	{/each}
	{#each rows.filter(row => !report?.managed?.some(p => p.id === row.namespace + '/' + row.name)) as row (row.namespace + '/' + row.name)}
		<div class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm">
			<h3 class="font-medium">{row.namespace}/{row.name} · {row.version}</h3>
			<p class="break-all">SHA-256 <code>{row.digest}</code></p>
			<p>Supplied by operator mount</p>
			{#if report?.withdrawals?.[row.digest]}
				{@const warning = report.withdrawals[row.digest]}
				<p role="alert">Withdrawn by {warning.source} · {warning.reason} <a class="underline" href={warning.advisory}>Advisory</a></p>
			{/if}
			<p>Requested grants · {row.grants.join(', ')}</p>
			<button class="rounded-lg border border-[var(--color-line)] px-3 py-1.5"
				disabled={busy} onclick={() => update(() => setApproval(row))}>{row.enabled ? 'Disable' : report?.recovery_mode ? 'Approve for next normal boot' : 'Approve and enable'}</button>
		</div>
	{:else}
		{#if !error && !report?.managed?.length}
			<p class="text-sm text-[var(--color-ink-muted)]">{busy ? 'Loading plugins…' : 'No plugin packages mounted.'}</p>
		{/if}
	{/each}
	{#if report}
		{#each report.managed ?? [] as item (item.id)}
			<ManagedPlugin {item} {report} {rows} {busy} {update} />
		{/each}
	{/if}
	{#if !report?.recovery_mode}<PluginSources staged={load} />{/if}
</section>
