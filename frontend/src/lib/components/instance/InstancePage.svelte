<script lang="ts" generics="Draft extends object">
	import { onMount, tick, type Snippet } from 'svelte';
	import { getConsole } from '#lib/consoleAuth.js';
	import { beforeNavigate } from '$app/navigation';
	import type { InstanceForm } from './InstanceForm.svelte.js';
	let { form, title, description, warning = '', children }: {
		form: InstanceForm<Draft>; title: string; description: string; warning?: string; children: Snippet
	} = $props();

	const shell = getConsole();
	async function submit(event: SubmitEvent) {
		event.preventDefault();
		await form.save(warning);
		if (form.saved && !form.dirty) shell?.refreshSummary();
	}

	beforeNavigate(navigation => {
		if (!form.dirty) return;
		// Cancelling a leave hands the choice to the browser's native unload dialog.
		if (navigation.type === 'leave' || !window.confirm('Discard unsaved changes and leave this page?')) navigation.cancel();
	});

	onMount(async () => {
		await form.load();
		await tick();
		const anchor = window.location.hash.slice(1);
		if (anchor) document.getElementById(anchor)?.scrollIntoView();
	});
</script>
<svelte:head><title>{title} · mcpelevator</title></svelte:head>
<section class="mx-auto flex w-full max-w-4xl flex-col gap-5 px-4 py-6 sm:px-8">
	<header class="space-y-1">
		<h1 class="text-2xl font-semibold tracking-tight text-ink">{title}</h1>
		<p class="text-sm text-ink-muted">{description}</p>
	</header>
	{#if form.denied}
		<p role="alert">Only an admin can change instance settings.</p>
	{:else if !form.draft}
		{#if form.error}
			<p role="alert">{form.error}</p><button type="button" onclick={() => form.load()}>Try again</button>
		{:else}<p role="status">Loading settings…</p>{/if}
	{:else}
		<form onsubmit={submit} class="flex flex-col gap-4 [&_[id]]:scroll-mt-32 md:[&_[id]]:scroll-mt-20">
			<fieldset disabled={form.saving} class="min-w-0 divide-y divide-line rounded-xl border border-line bg-surface">
				{@render children()}
			</fieldset>
			{#if form.error}<p role="alert" class="text-sm text-state-failed">{form.error}</p>{/if}
			{#if form.dirty}
				<div class="sticky bottom-3 flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface p-3">
					<p class="mr-auto text-sm font-medium text-ink">Unsaved changes</p>
					<button type="button" disabled={form.saving} onclick={() => form.discard()} class="rounded-lg border border-line px-3 py-2 text-sm">Discard</button>
					<button type="submit" disabled={form.saving} class="rounded-lg bg-accent px-3 py-2 text-sm font-semibold text-accent-ink">{form.saving ? 'Saving…' : 'Save changes'}</button>
				</div>
			{:else if form.saved}<p role="status" class="text-sm text-ink-muted">Changes saved.</p>{/if}
		</form>
	{/if}
</section>
