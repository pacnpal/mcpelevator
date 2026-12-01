<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage } from '#lib/api.js';
	import { finishAccount } from '#lib/pluginOAuth.js';
	let message = $state('Completing account authorization…');
	onMount(() => {
		const fragment = window.location.hash;
		window.history.replaceState(window.history.state, '', window.location.pathname);
		void finishAccount(fragment)
			.then(id => window.location.replace('/settings?tab=plugins&integration=' + encodeURIComponent(id)))
			.catch(e => message = errorMessage(e));
	});
</script>

<svelte:head><title>Account authorization · mcpelevator</title></svelte:head>
<section class="space-y-4">
	<h1 class="text-xl font-semibold">Account authorization</h1>
	<p role="status">{message}</p>
	<a class="underline" href="/settings?tab=plugins">Return to plugins</a>
</section>
