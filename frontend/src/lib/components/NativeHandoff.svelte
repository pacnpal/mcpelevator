<script lang="ts">
	import { onDestroy } from 'svelte';
	import { errorMessage, request } from '#lib/api.js';
	import type { ConnectionReport, NativeCellTarget, NativeObservation } from '#lib/diagnostics.js';
	import CopyButton from './CopyButton.svelte';

	let { path, target, initial }: {
		path: string; target?: NativeCellTarget; initial?: NativeObservation;
	} = $props();
	let report = $state<(ConnectionReport & NativeObservation) | null>(null);
	let busy = $state(false);
	let error = $state('');
	const bridge = $derived(report?.stages.find(stage => stage.stage === 'bridge'));
	const locator = $derived(target && report ? report.native_locator : initial?.native_locator);
	const status = $derived(report ? report.native_target : busy || error ? undefined : initial?.native_target);
	let active: AbortController | undefined;
	onDestroy(() => active?.abort());

	async function check() {
		if (busy) return;
		const controller = new AbortController();
		active = controller;
		busy = true;
		report = null;
		error = '';
		try {
			const result = await request<ConnectionReport & NativeObservation>(path, {
				method: 'POST', signal: controller.signal,
				...(target ? { headers: { 'content-type': 'application/json' }, body: JSON.stringify(target) } : {})
			});
			if (!controller.signal.aborted) report = result;
		} catch (err) {
			if (!controller.signal.aborted) error = errorMessage(err);
		} finally {
			if (!controller.signal.aborted) busy = false;
		}
	}
</script>

<section class="space-y-2 border-t border-[var(--color-line)] pt-3 text-sm" aria-label="Native handoff">
	<h3 class="font-semibold">Native handoff</h3>
	{#if locator}
		<div class="flex flex-wrap items-center gap-2">
			<code class="min-w-0 break-all">{locator}</code>
			{#if locator.startsWith('https://')}
				<a class="underline" href={locator} target="_blank" rel="noopener noreferrer">Open native object</a>
			{/if}
			<CopyButton value={locator} label="native locator" text="Copy locator" />
		</div>
	{/if}
	<button type="button" class="rounded border border-[var(--color-line)] px-3 py-1.5"
		disabled={busy} onclick={check}>{busy ? 'Checking…' : 'Check native handoff'}</button>
	{#if error}<p role="alert">{error}</p>{/if}
	{#if status}
		<ul aria-live="polite">
			<li>{bridge?.status === 'pass' ? 'Bridge online' : bridge?.status === 'fail' ? 'Bridge check failed' : 'Bridge status unknown'}</li>
			<li>Application {status.application}</li>
			<li>Document {status.document}</li>
			<li>Execution target {status.execution_target}</li>
		</ul>
	{/if}
</section>
