<script lang="ts">
	import type { Component } from 'svelte';
	import Layout from '../+layout.svelte';

	let { Route }: { Route: Component } = $props();
</script>

<Layout>
	<Route />
</Layout>
