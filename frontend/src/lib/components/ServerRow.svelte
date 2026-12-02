<script lang="ts">
	import { goto } from '$app/navigation';
	import type { Snippet } from 'svelte';

	import { cloneServer, deleteServer, errorMessage } from '#lib/api.js';
	import { formatCountdown, formatElapsed } from '#lib/startup.js';
	import type { ServerSummary } from '#lib/types.js';
	import CopyButton from './CopyButton.svelte';
	import CopyMenu from './CopyMenu.svelte';
	import StartupFloors from './StartupFloors.svelte';
	import RestartButton from './RestartButton.svelte';
	import ServerActionButton from './ServerActionButton.svelte';
	import RunnerBadge from './RunnerBadge.svelte';
	import StatePill from './StatePill.svelte';

	let {
		server,
		dailyCalls,
		pendingServerActions,
		bulkBusy = false,
		pendingClones,
		selection,
		onchange,
		ondelete,
		onerror
	}: {
		server: ServerSummary;
		dailyCalls?: number;
		pendingServerActions?: Set<string>;
		bulkBusy?: boolean;
		pendingClones?: Set<string>;
		selection?: Snippet;
		/** Called with the updated summary after a successful primary action. */
		onchange?: (next: ServerSummary) => void;
		/** Called with the deleted server's id after a successful delete. */
		ondelete?: (id: string) => void;
		/** Called with a human-readable message if an action fails. */
		onerror?: (message: string) => void;
	} = $props();

	let menuOpen = $state(false);
	let confirmDelete = $state(false);
	let deleting = $state(false);
	let cloning = $state(false);
	let primaryBusy = $state(false);
	let restartBusy = $state(false);
	const cloneLocked = $derived(cloning || bulkBusy || pendingClones?.has(server.id));
	const lifecycleLocked = $derived(pendingServerActions?.has(server.id) || primaryBusy || restartBusy || deleting || cloning);
	let menuEl = $state<HTMLElement>();
	let menuButton = $state<HTMLButtonElement>();

	const startup = $derived(server.startup_status);
	const startupElapsed = $derived(startup ? formatElapsed(startup.activation_started_at) : null);
	const startupCountdown = $derived(
		startup ? formatCountdown(startup.next_retry_at ?? startup.deadline_at) : null
	);

	const endpointParts = $derived(server.urls.mcp?.match(/^(https?:\/\/[^/]+)(\/.*)$/));
	const detailHref = $derived(`/server/${server.id}`);

	function closeMenu() {
		menuOpen = false;
		confirmDelete = false;
	}

	// Close the kebab menu on an outside pointer/escape. We attach native
	// listeners imperatively (not via svelte:window) so Svelte's event
	// delegation can't reorder them against the toggle click, and we listen on
	// `pointerdown` so selecting a menu item still fires its own click first.
	$effect(() => {
		if (!menuOpen) return;
		const onPointer = (e: PointerEvent) => {
			if (e.target instanceof Node && !menuEl?.contains(e.target)) closeMenu();
		};
		const onKey = (e: KeyboardEvent) => {
			if (e.key === 'Escape') {
				closeMenu();
				menuButton?.focus();
			}
		};
		// Defer attaching until after the opening click has fully settled.
		const id = setTimeout(() => {
			document.addEventListener('pointerdown', onPointer);
			document.addEventListener('keydown', onKey);
		}, 0);
		return () => {
			clearTimeout(id);
			document.removeEventListener('pointerdown', onPointer);
			document.removeEventListener('keydown', onKey);
		};
	});

	async function doClone() {
		if (cloneLocked) return;
		const id = server.id;
		const requests = pendingClones;
		requests?.add(id);
		cloning = true;
		try {
			const copy = await cloneServer(id);
			closeMenu();
			// Land on the copy so it can be reviewed/edited, then enabled.
			await goto(`/server/${copy.id}`);
		} catch (err) {
			onerror?.(errorMessage(err));
		} finally {
			// goto resolves `false` (no throw) when a navigation is aborted, so reset
			// in finally — otherwise the Clone button could stay stuck disabled.
			requests?.delete(id);
			cloning = false;
		}
	}

	async function doDelete() {
		if (lifecycleLocked) return;
		deleting = true;
		const id = server.id;
		const requests = pendingServerActions;
		requests?.add(id);
		try {
			await deleteServer(server.id);
			ondelete?.(server.id);
		} catch (err) {
			const message =
				err instanceof Error ? err.message : 'Failed to delete server';
			onerror?.(message);
			closeMenu();
		} finally {
			deleting = false;
			requests?.delete(id);
		}
	}
</script>

{#snippet spinner(size: string)}
	<svg class="{size} animate-spin" viewBox="0 0 24 24" fill="none" aria-hidden="true">
		<circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2.5" stroke-opacity="0.25" />
		<path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" />
	</svg>
{/snippet}

<tr class="server-row border-t border-line align-top text-sm text-ink-muted">
	<td class="identity">
		<div class="flex min-w-0 items-start gap-1">
			{@render selection?.()}
			<div class="min-w-0 flex-1">
				<a href={detailHref} class="block break-words font-semibold text-ink hover:underline">{server.name}</a>
				{#if server.urls.mcp}
					<div class="mt-1 flex min-w-0 items-center gap-2">
						<code class="flex min-w-0 flex-1 text-xs" title={server.urls.mcp}>
							{#if endpointParts}<span class="truncate">{endpointParts[1]}</span>{/if}<span class="max-w-full shrink-0 truncate">{endpointParts?.[2] ?? server.urls.mcp}</span>
						</code>
						<span class="shrink-0"><CopyButton value={server.urls.mcp} label="MCP" iconOnly /></span>
					</div>
				{:else}
					<span class="text-xs">MCP off</span>
				{/if}
				{#if server.transports.rest_openapi}<span class="text-xs">+ REST</span>{/if}
			</div>
		</div>
	</td>
	<td class="runtime">
		{#if startup || server.last_error}
			<details class="state-details group">
				<summary class="inline-flex cursor-pointer list-none items-center gap-1 rounded-full hover:text-ink">
					<StatePill state={server.state} startupStatus={startup} />
					<span class="sr-only"> {startup ? 'Startup details' : 'Error details'}</span>
					<svg class="size-3.5 shrink-0 group-open:rotate-180" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
						<path d="m5 8 5 5 5-5" />
					</svg>
				</summary>
				{#if startup}
					<div class="mt-2 grid gap-1">
						<StartupFloors status={startup} compact />
						{#if startupElapsed || startupCountdown}
							<p class="flex flex-wrap gap-x-2 text-xs tabular-nums">
								{#if startupElapsed}<span>{startupElapsed} elapsed</span>{/if}
								{#if startupCountdown}<span>{startup.next_retry_at ? `retry in ${startupCountdown}` : `${startupCountdown} until timeout`}</span>{/if}
							</p>
						{/if}
						{#if startup.message}<p class="text-xs">{startup.message}</p>{/if}
					</div>
				{:else}
					<p class="mt-2 text-xs text-state-failed">{server.last_error}</p>
				{/if}
			</details>
		{:else}
			<StatePill state={server.state} />
		{/if}
		{#if server.state === 'idle' && !startup}
			<span class="mt-1 flex items-start gap-1 text-xs text-ink-muted">
				<svg class="size-4 shrink-0 text-state-idle" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
					<path d="M3 1v17h14V1M10 1v8" /><rect x="6" y="9" width="8" height="7" rx="1" /><path d="M10 11v5" />
				</svg>
				parked · wakes on the next request
			</span>
		{/if}
	</td>
	<td><span class="mobile-label">Runner</span><RunnerBadge runner={server.runner} /></td>
	<td class="tabular-nums"><span class="mobile-label">Tools</span>{server.tools_count}</td>
	<td class="tabular-nums">
		<span class="mobile-label">Calls · 24h</span>
		{#if dailyCalls === undefined}
			<span title="Usage unavailable"><span aria-hidden="true">—</span><span class="sr-only">Usage unavailable</span></span>
		{:else}
			{dailyCalls}
		{/if}
	</td>
	<td>
		<span class="mobile-label">Auth</span>
		{#if server.auth === 'none' && server.enabled && server.no_auth_when_exposed === false}
			<span>No auth provider</span>
			<span class="block text-xs">Restricted in Expose mode</span>
		{:else if server.auth === 'none'}
			<span class="inline-flex items-center gap-1 whitespace-nowrap">
				<svg class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true">
					<rect x="3" y="10" width="15" height="11" rx="2" /><path d="M10 10V6a5 5 0 0 1 10 0" />
				</svg>
				No auth
			</span>
		{:else}
			{server.auth === 'bearer' ? 'Bearer' : 'OAuth'}
		{/if}
	</td>
	<td class="row-actions">
		<div class="flex items-center justify-end gap-1">
			<ServerActionButton
				{server}
				bind:busy={primaryBusy}
				disabled={lifecycleLocked}
				size="sm"
				{onchange}
				{onerror}
			/>
			<div bind:this={menuEl} class="relative">
				<button
					bind:this={menuButton}
					type="button"
					onclick={() => {
						menuOpen = !menuOpen;
						confirmDelete = false;
					}}
					aria-haspopup="menu"
					aria-expanded={menuOpen}
					aria-label="Server actions"
					class="rounded-md p-1.5 text-[var(--color-ink-dim)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)]"
				>
					<svg class="size-4" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
						<circle cx="12" cy="5" r="1.6" />
						<circle cx="12" cy="12" r="1.6" />
						<circle cx="12" cy="19" r="1.6" />
					</svg>
				</button>

				{#if menuOpen}
					<div
						role="menu"
						class="absolute right-0 top-full z-20 mt-1 w-44 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-elevated)] py-1"
					>
						{#if !confirmDelete}
							<a
								href={detailHref}
								role="menuitem"
								class="flex items-center gap-2 px-3 py-2 text-sm text-[var(--color-ink-muted)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)]"
							>
								<svg
									class="size-4"
									viewBox="0 0 24 24"
									fill="none"
									stroke="currentColor"
									stroke-width="2"
									stroke-linecap="round"
									stroke-linejoin="round"
									aria-hidden="true"
								>
									<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
									<circle cx="12" cy="12" r="3" />
								</svg>
								View details
							</a>
							<a
								href={`${detailHref}/edit`}
								role="menuitem"
								class="flex items-center gap-2 px-3 py-2 text-sm text-[var(--color-ink-muted)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)]"
							>
								<svg
									class="size-4"
									viewBox="0 0 24 24"
									fill="none"
									stroke="currentColor"
									stroke-width="2"
									stroke-linecap="round"
									stroke-linejoin="round"
									aria-hidden="true"
								>
									<path d="M12 20h9" />
									<path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
								</svg>
								Edit
							</a>
							<div class="px-3 py-1">
								<CopyMenu {server} align="end" />
							</div>
							{#if server.enabled}
								<!-- Same restart as the detail page — one component, so the action means
								     the same thing here. Only for a DESIRED server: a stopped one has no
								     bridge to bounce (the footer's Start is its action). -->
								<RestartButton
									target={{ kind: 'server', id: server.id }}
									variant="menuitem"
									bind:busy={restartBusy}
									disabled={lifecycleLocked}
									onrestarted={(next) => {
										closeMenu();
										if (next) onchange?.(next);
									}}
									{onerror}
								/>
							{/if}
							{#if server.runner !== 'mcpelevator' && server.runner !== 'publication'}
								<button
									type="button"
									role="menuitem"
									onclick={doClone}
									disabled={cloneLocked}
									aria-busy={cloning}
									class="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-[var(--color-ink-muted)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)] disabled:cursor-wait disabled:opacity-70"
								>
									{#if cloning}
										{@render spinner('size-4')}
									{:else}
										<svg
											class="size-4"
											viewBox="0 0 24 24"
											fill="none"
											stroke="currentColor"
											stroke-width="2"
											stroke-linecap="round"
											stroke-linejoin="round"
											aria-hidden="true"
										>
											<rect x="9" y="9" width="11" height="11" rx="2" />
											<path d="M5 15V5a2 2 0 0 1 2-2h10" />
										</svg>
									{/if}
									Clone
								</button>
							{/if}
							{#if server.runner !== 'mcpelevator'}
								<button
									type="button"
									role="menuitem"
									onclick={() => (confirmDelete = true)}
									disabled={lifecycleLocked}
									class="flex w-full items-center gap-2 px-3 py-2 text-left text-sm transition hover:bg-[color-mix(in_oklab,var(--color-state-failed)_12%,transparent)] disabled:cursor-wait disabled:opacity-70"
									style="color: var(--color-state-failed);"
								>
									<svg
										class="size-4"
										viewBox="0 0 24 24"
										fill="none"
										stroke="currentColor"
										stroke-width="2"
										stroke-linecap="round"
										stroke-linejoin="round"
										aria-hidden="true"
									>
										<path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m2 0v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" />
									</svg>
									Delete
								</button>
							{/if}
						{:else}
							<div class="flex flex-col gap-2 px-3 py-2.5">
								<p class="text-xs leading-snug text-[var(--color-ink)]">
									Delete <span class="font-semibold">{server.name}</span>? This stops
									and removes it.
								</p>
								<div class="flex items-center gap-1.5">
									<button
										type="button"
										onclick={doDelete}
										disabled={lifecycleLocked}
										aria-busy={deleting}
										class="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-semibold text-[var(--color-on-failed)] transition disabled:cursor-wait disabled:opacity-70"
										style="background-color: var(--color-state-failed);"
									>
										{#if deleting}
											{@render spinner('size-3.5')}
											Deleting
										{:else}
											Delete
										{/if}
									</button>
									<button
										type="button"
										onclick={() => (confirmDelete = false)}
										disabled={deleting}
										class="rounded-md border border-[var(--color-line)] px-2 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition hover:text-[var(--color-ink)]"
									>
										Cancel
									</button>
								</div>
							</div>
						{/if}
					</div>
				{/if}
			</div>
		</div>
	</td>
</tr>

<style>
	td { padding: 0.75rem 0.5rem; overflow-wrap: anywhere; }
	td:first-child { padding-inline-start: 1rem; }
	td:last-child { padding-inline-end: 1rem; }
	.identity { width: 34%; max-width: 0; }
	.runtime { width: 25%; max-width: 0; }
	.mobile-label { display: none; }
	.state-details summary::-webkit-details-marker { display: none; }
	@container servers (max-width: 54rem) {
		.server-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.55rem 1rem; padding: 1rem; }
		td, td:first-child, td:last-child { padding: 0; }
		.identity, .runtime { width: auto; max-width: none; }
		.identity { grid-column: 1 / -1; }
		.mobile-label { display: inline; margin-right: 0.4rem; font-size: 0.75rem; }
		.row-actions { grid-column: 1 / -1; }
	}
</style>
