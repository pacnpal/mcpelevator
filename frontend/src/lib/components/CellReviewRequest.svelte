<script lang="ts">
	import { errorMessage, request } from '#lib/api.js';

	let { path, edit, label }: {path: string; edit: object; label: string} = $props();
	let operation = $state('');
	let message = $state('');
	let busy = $state(false);

	async function review() {
		if (busy) return;
		busy = true;
		try {
			const result = await request<{status: string; operation_id?: string}>(
				path, {
					method: 'POST', headers: {'content-type': 'application/json'},
					body: JSON.stringify(edit)
				}
			);
			operation = result.operation_id ?? '';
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
{:else}
	<button class="w-fit rounded border px-3 py-1" disabled={busy} onclick={review}>{label}</button>
{/if}
{#if message}<p role="status">{message}</p>{/if}
