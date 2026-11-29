<script lang="ts">
	import CellReviewRequest from './CellReviewRequest.svelte';

	let { serverId, proposal }: { serverId: string; proposal: Record<string, unknown> } = $props();
	const prefix = $derived(`/api/blueprints/procedures/${encodeURIComponent(serverId)}/`);
	const revision = $derived(typeof proposal.review_path === 'string' && proposal.review_path.startsWith(prefix)
		? /^([a-zA-Z0-9_-]+)\/review$/.exec(proposal.review_path.slice(prefix.length))?.[1] : null);
</script>

{#if revision && proposal.edit && typeof proposal.edit === 'object'}
	<CellReviewRequest label="Prepare cell review" edit={proposal.edit}
		path={`/blueprints/procedures/${encodeURIComponent(serverId)}/${revision}/review`} />
{/if}
