<script lang="ts">
	import VerificationDetails from './VerificationDetails.svelte';
	import type { VerifyObservation } from '#lib/diagnostics.js';
	import AccountViewer from './AccountViewer.svelte';
	import { onMount } from 'svelte';
	import { request } from '#lib/api.js';

	const labels = {
		build: 'Build', login: 'Sign in', verify: 'Verify account', start: 'Start Server', disconnect: 'Disconnect'
	};
	type Action = keyof typeof labels;
	type Outcome = { state: string; remedy?: string; observation?: VerifyObservation };
	type Info = Outcome & {
		desktop_display?: boolean; dashboard_viewer?: boolean; machine?: string; profile?: string; commands?: Partial<Record<Action, string>>; terminal?: string
	};
	let { serverId }: { serverId: string } = $props();
	let info = $state<Info>();
	let busy = $state<Action>();
	let message = $state('');
	let observation = $state<VerifyObservation>();
	const endpoint = $derived(`/servers/${serverId}/account-setup`);

	onMount(() => {
		const controller = new AbortController();
		request<Info>(endpoint, { signal: controller.signal })
			.then(result => { info = result; }).catch(() => {});
		return () => controller.abort();
	});

	async function run(action: Action) {
		if (busy) return;
		busy = action;
		observation = undefined;
		message = '';
		try {
			const result = await request<Outcome>(`${endpoint}/${action}`, { method: 'POST' });
			if (action === 'verify') observation = result.observation;
			message = result.remedy ?? result.state.replaceAll('-', ' ');
		} catch (error) {
			message = error instanceof Error ? error.message : 'Account setup failed.';
		} finally {
			busy = undefined;
		}
	}
</script>

{#if info}
	<section class="rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5">
		<h2 class="text-sm font-semibold">Account setup</h2>
		{#if info.remedy}<p class="mt-2 text-sm">{info.remedy}</p>{/if}
		{#if info.commands}
			<p class="mt-2 text-sm">Machine <strong>{info.machine}</strong> · Profile <code>{info.profile}</code></p>
			<div class="mt-3 grid gap-2">
				{#each Object.entries(info.commands) as [action, command]}
					<div class="flex flex-wrap items-center gap-3">
						{#if action === 'login' && info.dashboard_viewer}
							<AccountViewer endpoint={endpoint + '/viewer'} />
						{/if}
						{#if action !== 'login' || !info.dashboard_viewer || info.desktop_display}
							<button type="button" aria-label={labels[action as Action]} disabled={!!busy}
								class="rounded border border-[var(--color-line)] px-3 py-1 text-sm disabled:opacity-50"
								onclick={() => run(action as Action)}>{labels[action as Action]}</button>
						{/if}
						<code class="break-all text-xs">{command}</code>
					</div>
				{/each}
			</div>
		{/if}
		{#if info.terminal}
			<p class="mt-3 text-sm">For password sign-in, run this in a private terminal on {info.machine}.</p>
			<code class="break-all text-xs">{info.terminal}</code>
		{/if}
		<p aria-live="polite" class="mt-2 text-sm">{busy ? `${labels[busy]} in progress…` : message}</p>
		{#if observation}<VerificationDetails {observation} />{/if}
	</section>
{/if}
