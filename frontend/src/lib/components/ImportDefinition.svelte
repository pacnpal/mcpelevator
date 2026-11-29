<script lang="ts">
	import { goto } from '$app/navigation';
	import { errorMessage } from '#lib/api.js';
	import { importDefinition } from '#lib/detached.js';

	let json = $state('');
	let busy = $state(false);
	let error = $state('');

	async function readFile(event: Event & { currentTarget: HTMLInputElement }) {
		const file = event.currentTarget.files?.[0];
		if (!file) return;
		try {
			json = await file.text();
			error = '';
		} catch {
			error = 'Could not read the definition file.';
		}
	}

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		if (busy) return;
		error = '';
		let definition: unknown;
		try {
			definition = JSON.parse(json);
		} catch {
			error = 'Enter a valid JSON definition.';
			return;
		}
		busy = true;
		try {
			const server = await importDefinition(definition);
			await goto(`/server/${server.id}/edit`);
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

<form class="flex flex-col gap-4" onsubmit={submit}>
	<label class="flex flex-col gap-2 text-sm font-medium">
		Select a definition file
		<input type="file" accept=".json,application/json" onchange={readFile} disabled={busy} />
	</label>
	<label class="flex flex-col gap-2 text-sm font-medium">
		Or paste the definition JSON
		<textarea bind:value={json} rows="8" spellcheck="false" disabled={busy}
			class="resize-y rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2.5 font-mono text-xs"></textarea>
	</label>
	<p class="text-sm text-[var(--color-ink-muted)]">The imported Server starts disabled. Add its own bindings before starting it.</p>
	{#if error}<p role="alert">{error}</p>{/if}
	<button type="submit" disabled={busy || !json.trim()}
		class="self-end rounded-lg bg-[var(--color-accent)] px-4 py-2 text-sm font-semibold text-[var(--color-accent-ink)] disabled:opacity-50">
		{busy ? 'Importing' : 'Import Server'}
	</button>
</form>
