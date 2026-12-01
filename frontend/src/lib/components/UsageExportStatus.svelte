<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, request } from '#lib/api.js';

	type ExportStatus = {
		url: string | null;
		has_bearer: boolean;
		lag_seconds: number | null;
		dropped: number;
	};

	let status = $state<ExportStatus | null>(null);
	let url = $state('');
	let bearerToken = $state('');
	let visible = $state(false);
	let busy = $state(false);
	let error = $state<string | null>(null);
	const refreshIntervalMs = 5000;

	async function refresh(updateUrl = true) {
		try {
			status = await request<ExportStatus>('/usage/export');
			if (updateUrl) url = status.url ?? '';
			visible = true;
			error = null;
		} catch (err) {
			if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
				visible = false;
				return;
			}
			error = err instanceof Error ? err.message : 'Could not load export status';
		}
	}

	async function save(event: SubmitEvent) {
		event.preventDefault();
		busy = true;
		error = null;
		try {
			await request('/usage/export', {
				method: 'PUT',
				headers: { 'content-type': 'application/json' },
				body: JSON.stringify({
					url,
					...(bearerToken ? { bearer_token: bearerToken } : {})
				})
			});
			bearerToken = '';
			await refresh();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Could not save export destination';
		} finally {
			busy = false;
		}
	}

	async function disable() {
		busy = true;
		error = null;
		try {
			await request('/usage/export', { method: 'DELETE' });
			await refresh();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Could not disable usage export';
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		void refresh();
		const timer = window.setInterval(() => void refresh(false), refreshIntervalMs);
		return () => window.clearInterval(timer);
	});
</script>

{#if visible}
	<section
		class="flex flex-col gap-3 rounded-[var(--radius-card)] border border-[var(--color-line)] bg-[var(--color-surface)] p-5"
		aria-labelledby="usage-export-heading"
	>
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h2 id="usage-export-heading" class="text-sm font-semibold text-[var(--color-ink)]">
				Hourly usage export
			</h2>
			{#if status?.url}
				<span class="text-xs text-[var(--color-ink-dim)]" role="status">
					{status.lag_seconds === null ? 'No export pending' : `${status.lag_seconds} seconds lag`}
					· {status.dropped} dropped
				</span>
			{/if}
		</div>

		<form class="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end" onsubmit={save}>
			<label class="flex flex-col gap-1 text-xs text-[var(--color-ink-dim)]">
				Destination URL
				<input
					bind:value={url}
					type="url"
					placeholder="https://observer.example/usage"
					required
					class="rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)]"
				/>
			</label>
			<label class="flex flex-col gap-1 text-xs text-[var(--color-ink-dim)]">
				Bearer credential {status?.has_bearer ? '(saved; leave blank to keep)' : '(optional)'}
				<input
					bind:value={bearerToken}
					type="password"
					autocomplete="new-password"
					placeholder="Never shown after saving"
					class="rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-3 py-2 text-sm text-[var(--color-ink)]"
				/>
			</label>
			<div class="flex gap-2">
				<button
					type="submit"
					disabled={busy}
					class="rounded-md bg-[var(--color-accent)] px-3 py-2 text-xs font-medium text-[var(--color-accent-ink)] disabled:opacity-50"
				>
					Save
				</button>
				{#if status?.url}
					<button
						type="button"
						disabled={busy}
						onclick={disable}
						class="rounded-md border border-[var(--color-line)] px-3 py-2 text-xs text-[var(--color-ink)] disabled:opacity-50"
					>
						Disable
					</button>
				{/if}
			</div>
		</form>
		{#if error}
			<p class="text-xs text-[var(--color-state-failed)]" role="alert">{error}</p>
		{/if}
	</section>
{/if}
