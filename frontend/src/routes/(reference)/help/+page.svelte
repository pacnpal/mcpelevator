<script lang="ts">
	import ReferenceData from '../ReferenceData.svelte';
	import HelpContent from './HelpContent.svelte';
</script>

<svelte:head><title>Help — mcpelevator</title></svelte:head>
<section class="flex max-w-3xl flex-col gap-5">
	<h1 id="help" class="text-2xl font-semibold tracking-tight text-ink">Help</h1>
	<ReferenceData>
		{#snippet children(user, baseUrl, servers)}
			<HelpContent {baseUrl} isAdmin={user.role === 'admin'}
				controlSlug={servers.find(server => server.runner === 'mcpelevator')?.slug ?? null} />
		{/snippet}
	</ReferenceData>
</section>
