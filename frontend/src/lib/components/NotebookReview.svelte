<script lang="ts">
	import { errorMessage, request } from '#lib/api.js';

	type Review = {
		status: string;
		server_id: string;
		blueprint: string;
		target: { document: string; execution_target: string; cell: string };
		before: string;
		replacement: string;
		expected_revision: string;
		expires_at: number;
	};

	let { operationId }: { operationId: string } = $props();
	const path = $derived(`/blueprints/changes/${encodeURIComponent(operationId)}`);
	const loaded = $derived(request<Review | { status: 'expired' }>(path));
	let outcome = $state<{ status: string; revision?: string } | null>(null);
	let busy = $state(false);
	let failure = $state('');

	async function decide(review: Review, decision: 'approve' | 'decline') {
		if (busy) return;
		busy = true;
		failure = '';
		const provider = review.blueprint.split('/').map(encodeURIComponent).join('/');
		const server = encodeURIComponent(review.server_id);
		try {
			const url = decision === 'decline' ? `${path}/decline` :
				`/blueprints/${provider}/servers/${server}/changes/${encodeURIComponent(operationId)}/apply`;
			outcome = await request(url, { method: 'POST' });
		} catch (err) {
			failure = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="min-w-0 space-y-4 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] p-5" aria-label="Notebook edit review">
	<h2 class="text-lg font-semibold">Review notebook edit</h2>
	{#await loaded}
		<p>Loading review…</p>
	{:then review}
		{#if 'target' in review}
			<dl class="grid gap-2 break-words text-sm sm:grid-cols-2">
				<div><dt>Server</dt><dd>{review.server_id}</dd></div>
				<div><dt>Provider</dt><dd>{review.blueprint}</dd></div>
				<div><dt>Document</dt><dd>{review.target.document}</dd></div>
				<div><dt>Execution target</dt><dd>{review.target.execution_target}</dd></div>
				<div><dt>Cell</dt><dd>{review.target.cell}</dd></div>
				<div><dt>Expected revision</dt><dd>{review.expected_revision}</dd></div>
				<div><dt>Review expires</dt><dd>{new Date(review.expires_at * 1000).toLocaleString()}</dd></div>
			</dl>
			<div class="grid min-w-0 gap-3 sm:grid-cols-2">
				<div><h3>Before</h3><pre>{review.before}</pre></div>
				<div><h3>Proposed replacement</h3><pre>{review.replacement}</pre></div>
			</div>
		{/if}
		<p role="status">Review status: {outcome?.status ?? review.status}</p>
		{#if outcome?.revision}<p>Applied revision {outcome.revision}</p>{/if}
		{#if 'target' in review && (outcome?.status ?? review.status) === 'pending'}
			<button type="button" class="rounded-lg bg-[var(--color-ink)] px-3 py-2 text-[var(--color-surface)]" disabled={busy} onclick={() => decide(review, 'approve')}>Approve edit</button>
			<button type="button" class="rounded-lg border border-[var(--color-line)] px-3 py-2" disabled={busy} onclick={() => decide(review, 'decline')}>Decline edit</button>
		{/if}
		{#if failure}<p role="alert">{failure}</p>{/if}
	{:catch error}
		<p role="alert">{errorMessage(error)}</p>
	{/await}
</section>

<style>
	dt, h3 { color: var(--color-ink-muted); font-size: .875rem; }
	pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 18rem; overflow: auto; }
</style>
