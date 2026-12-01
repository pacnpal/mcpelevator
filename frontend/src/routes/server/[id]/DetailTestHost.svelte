<script lang="ts">
	import Layout from './+layout.svelte';
	import Detail from './+page.svelte';
	import Edit from './edit/+page.svelte';
	let { editing }: { editing: boolean } = $props();
</script>

<Layout>{#if editing}<Edit />{:else}<Detail />{/if}</Layout>
