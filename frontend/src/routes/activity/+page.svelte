<script lang="ts">
	import { page } from '$app/state';
	import { getConsoleUser } from '#lib/consoleAuth.js';
	import Feed from './Feed.svelte';

	const categories = ['lifecycle', 'health', 'config', 'access'];
	const readUser = getConsoleUser();
	const user = $derived(readUser?.());
	const visibleCategories = $derived(categories.filter(value => value !== 'access' || user?.role !== 'member'));
	const server = $derived(page.url.searchParams.get('server') || '');
	const category = $derived(categories.find(value => value === page.url.searchParams.get('category')) || '');

	function href(category: string, server: string) {
		const query = new URLSearchParams(page.url.search);
		if (category) query.set('category', category);
		else query.delete('category');
		if (server) query.set('server', server);
		else query.delete('server');
		return '/activity' + (query.size ? '?' + query.toString() : '');
	}
</script>

<svelte:head><title>Activity · mcpelevator</title></svelte:head>

<section class="mx-auto grid w-full max-w-5xl gap-5">
	<header class="grid gap-1">
		<h1 class="text-2xl font-semibold tracking-tight">Activity</h1>
		<p class="text-sm text-ink-muted">{user?.role === 'admin' ? 'Server state, configuration saves and access changes across this instance.' : 'State and configuration changes for your servers.'}</p>
	</header>
	<nav class="flex flex-wrap gap-1" aria-label="Activity categories">
		{#each ['', ...visibleCategories] as value (value)}
			<a href={href(value, server)} aria-current={category === value ? 'page' : undefined}
				class="rounded-lg border border-line px-3 py-2 text-sm font-medium capitalize text-ink-muted aria-[current=page]:border-accent aria-[current=page]:bg-surface-2 aria-[current=page]:text-ink">
				{value ? value[0].toUpperCase() + value.slice(1) : 'All events'}
			</a>
		{/each}
	</nav>
	{#if !readUser || user}
		{#key JSON.stringify([server, category, user?.role, user?.id])}
			<Feed {server} {category} {href} />
		{/key}
	{/if}
</section>
