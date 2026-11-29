<script lang="ts">
	import type { AuthoringInput } from '#lib/publication.js';

	let { blueprint, load }: { blueprint: string; load: (input: AuthoringInput) => void } = $props();
	let raw = $state('');
	let error = $state('');

	function useTemplate() {
		try {
			const template = JSON.parse(raw);
			const input = template?.input;
			if (template.blueprint !== blueprint || typeof input?.title !== 'string' ||
				!Array.isArray(input.steps) || !input.steps.length || input.steps.length > 8 ||
				!input.steps.every((s: {step?: unknown} | null) => typeof s?.step === 'string') ||
				(input.input_name !== undefined && typeof input.input_name !== 'string')) {
				throw new Error();
			}
			load({
				title: input.title,
				steps: input.steps.map((s: { step: string }) => ({step: s.step})),
				...(input.input_name ? {input_name: input.input_name} : {})
			});
			raw = '';
			error = '';
		} catch {
			error = 'Choose a template for this blueprint with one to eight selected steps.';
		}
	}
</script>

<details>
	<summary class="cursor-pointer text-sm font-medium">Import procedure template</summary>
	<textarea aria-label="Import procedure template" maxlength="16384" bind:value={raw}
		class="my-2 w-full rounded border p-2 font-mono text-sm"></textarea>
	<button class="rounded border px-3 py-1" onclick={useTemplate}>Use template</button>
	{#if error}<p role="alert">{error}</p>{/if}
</details>
