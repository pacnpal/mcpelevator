<script lang="ts">
	import ReferenceData from '../ReferenceData.svelte';
	import AboutContent from './AboutContent.svelte';
</script>

<svelte:head><title>About — mcpelevator</title></svelte:head>
<section class="flex max-w-3xl flex-col gap-5">
	<h1 id="about" class="text-2xl font-semibold tracking-tight text-ink">About</h1>
	<ReferenceData>
		{#snippet children(user, baseUrl, servers)}
			<AboutContent {user} {baseUrl} serverCount={servers.length} />
		{/snippet}
	</ReferenceData>
</section>
