<script lang="ts">
	import CellReviewRequest from './CellReviewRequest.svelte';

	let { serverId, proposal }: { serverId: string; proposal: Record<string, unknown> } = $props();
	const prefix = $derived(`/api/blueprints/procedures/${encodeURIComponent(serverId)}/`);
	const revision = $derived(typeof proposal.review_path === 'string' && proposal.review_path.startsWith(prefix)
		? /^([a-zA-Z0-9_-]+)\/review$/.exec(proposal.review_path.slice(prefix.length))?.[1] : null);
	const procedure = $derived(`/blueprints/procedures/${encodeURIComponent(serverId)}/${revision}`);
</script>

{#if revision && proposal.edit && typeof proposal.edit === 'object'}
	{#key JSON.stringify([procedure, proposal.edit])}
		<CellReviewRequest label="Prepare cell review" edit={proposal.edit}
			path={`${procedure}/review`} inspectPath={`${procedure}/inspect`} />
	{/key}
{/if}
