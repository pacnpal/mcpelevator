<script lang="ts">
	import { errorMessage, request, requireServerToken } from '#lib/api.js';
	import { onDestroy } from 'svelte';
	import { serverLabel } from '#lib/serverLabel.js';
	import type { ServerSummary } from '#lib/types.js';

	let { servers, onupdated }: {
		servers: ServerSummary[];
		onupdated: (server: ServerSummary) => void;
	} = $props();

	interface Summary {
		token_count: number;
		posture: {
			default_server_auth: string;
			control_plane_auth: string;
			control_enforced: boolean;
			public_url: string | null;
			sso_enabled: boolean;
		};
	}

	const lifetime = new AbortController();
	onDestroy(() => lifetime.abort());
	let summary = $state<Summary | null | undefined>(undefined);
	const affected = $derived(servers
		.filter(s => s.state === 'running' && !s.startup_status && s.accepts_unauthenticated_requests)
		.map(s => ({ id: s.id, label: serverLabel(s, servers) })));
	const unknown = $derived(servers.some(s => s.state === 'running' && s.accepts_unauthenticated_requests == null));
	let reviewed = $state<{ id: string; label: string }[] | null>(null);
	let busy = $state(false);
	let result = $state('');
	let failures = $state<string[]>([]);

	$effect(() => {
		let cancelled = false;
		let timer: ReturnType<typeof setTimeout>;
		async function refresh() {
			try {
				const next = await request<Summary>('/shell/summary?overview=true', { signal: lifetime.signal });
				if (!cancelled) summary = next;
			} catch {
				if (!cancelled) summary = null;
			} finally {
				if (!cancelled) timer = setTimeout(refresh, 60_000);
			}
		}
		void refresh();
		return () => { cancelled = true; clearTimeout(timer); };
	});

	function review() {
		reviewed = affected;
		result = '';
		failures = [];
	}

	async function protect() {
		if (busy || !reviewed) return;
		const targets = reviewed;
		busy = true;
		const errors: string[] = [];
		for (const server of targets) {
			if (lifetime.signal.aborted) return;
			try {
				const updated = await requireServerToken(server.id, lifetime.signal);
				if (lifetime.signal.aborted) return;
				onupdated(updated);
			} catch (error) {
				if (lifetime.signal.aborted) return;
				errors.push(server.label + ': ' + errorMessage(error));
			}
		}
		result = 'Protected ' + (targets.length - errors.length) + ' of ' + targets.length + (targets.length === 1 ? ' server.' : ' servers.');
		failures = errors;
		busy = false;
		reviewed = null;
	}
</script>

{#if summary?.posture}
	<dl class="mt-2 grid grid-cols-[1fr_auto] gap-x-2 gap-y-1">
		<dt>Default server auth</dt><dd class="capitalize">{summary.posture.default_server_auth}</dd>
		<dt>Control-plane auth</dt><dd>{summary.posture.control_enforced ? 'Required' : 'Local access'} ({summary.posture.control_plane_auth})</dd>
		<dt>Public URL</dt><dd>{summary.posture.public_url ?? 'Not set'}</dd>
		<dt>Active tokens</dt><dd>{summary.token_count}</dd>
		<dt>SSO</dt><dd>{summary.posture.sso_enabled ? 'On' : 'Off'}</dd>
	</dl>
{:else}
	<p class="mt-2">{summary === undefined ? 'Loading settings…' : 'Settings unavailable.'}</p>
{/if}

<div class="mt-3 border-t border-line pt-2">
	{#if reviewed}
		<p class="font-medium text-ink">Require a bearer token for {reviewed.map(s => s.label).join(', ')}?</p>
		<p>Clients will need a valid token for these servers.</p>
		<div class="mt-2 flex flex-wrap gap-2">
			<button class="confirm" disabled={busy} onclick={protect}>{busy ? 'Applying…' : 'Confirm for ' + reviewed.length + (reviewed.length === 1 ? ' server' : ' servers')}</button>
			<button disabled={busy} onclick={() => reviewed = null}>Cancel</button>
		</div>
	{:else if affected.length}
		<p class="font-medium text-state-unhealthy">Running without authentication</p>
		<p class="break-words">{affected.map(s => s.label).join(', ')}</p>
		<button class="mt-2" onclick={review}>Require a token</button>
	{:else if unknown}
		<p>Current server protection unavailable.</p>
	{:else}
		<p>No running servers without authentication.</p>
	{/if}
	<div role="status">
		{#if result}<p class="mt-2 text-ink">{result}</p>{/if}
		{#if failures.length}
			<ul class="list-inside list-disc break-words text-state-unhealthy">
				{#each failures as failure}<li>{failure}</li>{/each}
			</ul>
		{/if}
	</div>
</div>

<style>
	dd { overflow-wrap: anywhere; text-align: right; font-weight: 550; color: var(--color-ink); }
	button { border: 1px solid var(--color-line-strong); border-radius: .4rem; padding: .3rem .6rem; font-weight: 600; color: var(--color-ink); cursor: pointer; }
	button.confirm { background: var(--color-accent); color: var(--color-accent-ink); }
	button:disabled { opacity: .65; cursor: wait; }
</style>
