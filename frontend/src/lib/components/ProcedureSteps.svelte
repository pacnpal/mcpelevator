<script lang="ts">
	import { untrack } from 'svelte';
	import CellReviewRequest from './CellReviewRequest.svelte';
	import { errorMessage, request } from '#lib/api.js';
	import type { Blueprint, Row } from '#lib/publication.js';

	let { blueprint, workspace, steps, change }: {
		blueprint: Blueprint; workspace: string; steps: Row[]; change: (next: Row[]) => void;
	} = $props();

	const changesPath = $derived(`/blueprints/${blueprint.notebookProvider}/servers/${encodeURIComponent(workspace)}/changes`);
	const choices = $derived(blueprint.workflowSteps ?? []);
	let chosen = $state('');
	let text = $state('');
	let result = $state<string | number | boolean | null>(null);
	let busy = $state(false);
	let error = $state('');
	let binding = $state({document: '', execution_target: '', cell: ''});
	// Imported and previously published steps have already been selected by the author.
	let trials = $state(untrack(() => steps.map(row => ({step: String(row.step), selected: true}))));

	async function tryStep() {
		const step = choices.find(s => s.id === chosen) ?? choices[0];
		if (busy || !step || !workspace) return;
		busy = true;
		error = '';
		result = null;
		try {
			const value = step.input === 'string' ? text : JSON.parse(text);
			const response = await request<{value: string | number | boolean; selection: {step: string}}>(
				`/blueprints/${blueprint.id}/try-step`, {
					method: 'POST', headers: {'content-type': 'application/json'},
					body: JSON.stringify({target: workspace, step: step.id, value})
				}
			);
			result = response.value;
			text = String(response.value);
			trials.push({step: response.selection.step, selected: false});
		} catch (cause) {
			error = errorMessage(cause);
		} finally {
			busy = false;
		}
	}
</script>

<fieldset disabled={busy} class="grid gap-2 text-sm">
	<legend class="mb-2 font-semibold">Notebook steps</legend>
	<label class="grid gap-1">Workflow step
		<select class="rounded border p-2" bind:value={chosen}>
			{#each choices as step}<option value={step.id}>{step.id} ({step.input} → {step.output})</option>{/each}
		</select>
	</label>
	<label class="grid gap-1">Trial text
		<textarea aria-label="Trial text" bind:value={text} maxlength="32768" class="rounded border p-2"></textarea>
	</label>
	<button class="justify-self-start rounded border px-3 py-1" disabled={!workspace || !choices.length || trials.length >= 32} onclick={tryStep}>Try step</button>
	{#if error}<p role="alert">{error}</p>{/if}
	{#if result !== null}
		<output class="whitespace-pre-wrap break-words">{result}</output>
	{/if}
	{#if blueprint.notebookProvider && workspace}
		<details>
			<summary>Inspect or rehearse a notebook edit</summary>
			<div class="my-2 grid gap-2 sm:grid-cols-3">
				<label>Document<input class="w-full rounded border p-2" name="document" bind:value={binding.document}/></label>
				<label>Execution target<input class="w-full rounded border p-2" name="execution_target" bind:value={binding.execution_target}/></label>
				<label>Cell<input class="w-full rounded border p-2" name="cell" bind:value={binding.cell}/></label>
			</div>
			{#key JSON.stringify([changesPath, binding, result])}
				<CellReviewRequest label="Preview trial edit"
					edit={{...binding, replacement: typeof result === 'string' ? result : undefined}}
					path={`${changesPath}/preview`} inspectPath={`${changesPath}/inspect`}/>
			{/key}
		</details>
	{/if}
	{#each trials as trial, i}
		<label>
			<input type="checkbox" aria-label={`Select trial ${i+1}`} checked={trial.selected}
				disabled={!trial.selected && steps.length >= 8}
				onchange={(event) => {
					trial.selected = event.currentTarget.checked;
					change(trials.filter(t => t.selected).map(({step}) => ({step})));
				}} />
			{i+1}. {trial.step}
		</label>
	{/each}
</fieldset>
