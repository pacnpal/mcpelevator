<script lang="ts">
	import Layout from './+layout.svelte';
	import Dashboard from './+page.svelte';
	import { page } from '$app/state';
</script>
<Layout>
	{#if page.url.pathname === '/'}<Dashboard />{/if}
</Layout>
