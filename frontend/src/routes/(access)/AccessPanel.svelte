<script lang="ts">
	import { page } from '$app/state';
	import { errorMessage } from '#lib/api.js';
	import type { Snippet } from 'svelte';

	let { pending, retry, children }: {pending: Promise<void>; retry: () => void; children: Snippet} = $props();
	let content = $state<HTMLElement>();
	$effect(() => {
		const hash = page.url.hash.slice(1);
		if (!hash || !content) return;
		content.querySelector<HTMLElement>(`#${CSS.escape(hash)}`)?.scrollIntoView();
	});
</script>

{#await pending}
	<p role="status" class="text-sm text-ink-muted">Loading…</p>
{:then}
	<section bind:this={content} class="flex min-w-0 flex-col gap-5">{@render children()}</section>
{:catch reason}
	<p role="alert" class="text-sm text-state-failed">{errorMessage(reason)}</p>
	<button class="rounded-lg border border-line px-3 py-2" onclick={retry}>Retry</button>
{/await}
