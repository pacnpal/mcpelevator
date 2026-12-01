<script lang="ts">
	import type { Component } from 'svelte';
	import Shell from '../+layout.svelte';
	import Access from './+layout.svelte';
	let { Route }: { Route: Component } = $props();
</script>

<Shell><Access><Route /></Access></Shell>
