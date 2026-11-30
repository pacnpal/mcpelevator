<script lang="ts">
	import { errorMessage, request } from '#lib/api.js';

	import type { NativeObservation } from '#lib/diagnostics.js';
	import NativeHandoff from './NativeHandoff.svelte';

	let { path, inspectPath, edit, label }: {
		path: string; inspectPath: string; edit: object; label: string;
	} = $props();
	const target = $derived(
		'document' in edit && typeof edit.document === 'string' && edit.document &&
		'execution_target' in edit && typeof edit.execution_target === 'string' && edit.execution_target &&
		'cell' in edit && typeof edit.cell === 'string' && edit.cell
			? { document: edit.document, execution_target: edit.execution_target, cell: edit.cell }
			: null
	);
	const hasReplacement = $derived('replacement' in edit && typeof edit.replacement === 'string');
	let initial = $state<NativeObservation>();
	let operation = $state('');
	let message = $state('');
	let busy = $state(false);

	async function review() {
		if (busy || !target || !hasReplacement) return;
		busy = true;
		try {
			const result = await request<{status: string; operation_id?: string} & NativeObservation>(
				path, {
					method: 'POST', headers: {'content-type': 'application/json'},
					body: JSON.stringify(edit)
				}
			);
			operation = result.operation_id ?? '';
			initial = result;
			message = result.status === 'draft' ? 'Draft only. The provider cannot guard this edit.' :
				result.status === 'unavailable' ? 'The selected cell is unavailable.' : '';
		} catch (cause) {
			message = errorMessage(cause);
		} finally {
			busy = false;
		}
	}
</script>

{#if operation}
	<a class="w-fit underline" target="_blank" rel="noopener" href={`/?review=${encodeURIComponent(operation)}`}>Open cell review</a>
{:else if hasReplacement}
	<button class="w-fit rounded border px-3 py-1" disabled={busy || !target} onclick={review}>{label}</button>
{/if}
{#if message}<p role="status">{message}</p>{/if}

{#if target && !operation}
	{#key initial}
		<NativeHandoff path={inspectPath} {target} {initial} />
	{/key}
{/if}
