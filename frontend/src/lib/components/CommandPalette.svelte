<script lang="ts">
	import { writeClipboard } from '#lib/clipboard.js';
	import { flashToast } from '#lib/toast.svelte.js';
	import { goto } from '$app/navigation';
	import { listGroups, listServers } from '#lib/api.js';
	import { groupsHref, navigationSections, reference } from '#lib/navigation.js';
	import type { GroupInfo, ServerSummary } from '#lib/types.js';
	import { SLOW_POLL_MS, primaryServerAction, type PrimaryServerAction } from '#lib/startup.js';
	import RestartButton from './RestartButton.svelte';
	import ServerActionButton from './ServerActionButton.svelte';
	import { tick, flushSync } from 'svelte';

	let { admin }: { admin: boolean } = $props();
	type Lifecycle = { action: PrimaryServerAction | 'restart'; server: ServerSummary };
	type Command = { label: string; detail: string } & ({ href: string } | { url: string } | Lifecycle);
	let pendingId = $state('');
	let error = $state('');
	let busy = $state(false);
	let cancelButton = $state<HTMLButtonElement>();
	let servers = $state<ServerSummary[]>([]);
	let groups = $state<GroupInfo[]>([]);
	let opened = $state(false);
	let query = $state('');
	let selected = $state('');
	let status = $state('');
	const commands = $derived.by(() => {
		const commands: Command[] = servers.map(s => ({
			label: s.name, detail: 'Server · ' + s.slug, href: '/server/' + encodeURIComponent(s.id)
		}));
		for (const group of groups) {
			commands.push({ label: group.name, detail: 'Group', href: groupsHref + '#group-row-' + encodeURIComponent(group.name) });
			commands.push({ label: 'Copy URL · ' + group.name, detail: 'Group', url: group.url });
		}
		for (const section of navigationSections(admin)) {
			for (const link of section.items) {
				commands.push({ ...link, detail: section.label });
				for (const setting of link.settings ?? []) {
					commands.push({ label: setting, href: link.href, detail: link.label + ' setting' });
				}
			}
		}
		for (const link of reference) commands.push({ ...link, detail: 'Reference' });
		commands.push({label: 'Add server', detail: 'Action', href: '/add'});
		for (const server of servers) {
			if (server.urls.mcp) commands.push({label: 'Copy URL · ' + server.name, detail: server.slug, url: server.urls.mcp});
			const action = primaryServerAction(server);
			if (action === 'start' && server.state === 'running') continue;
			const label = { start: 'Start', stop: 'Stop', retry: 'Retry' }[action];
			commands.push({ action, server, label: label + ' ' + server.name, detail: 'Server action · ' + server.slug });
			if (server.enabled) commands.push({ action: 'restart', server, label: 'Restart ' + server.name, detail: 'Server action · ' + server.slug });
		}
		return commands;
	});
	const results = $derived.by(() => {
		const words = query.trim().toLowerCase().split(/\s+/);
		return commands.filter(c => words.every(w => (c.label + ' ' + c.detail).toLowerCase().includes(w)));
	});
	function commandId(command: Command) {
		if ('action' in command) return command.action + ':' + command.server.id;
		const target = 'href' in command ? command.href : command.url;
		return target + ' ' + command.label;
	}
	const pending = $derived(commands.find(c => commandId(c) === pendingId));
	const index = $derived(Math.max(0, results.findIndex(c => commandId(c) === selected)));

	$effect(() => {
		if (!opened) return;
		let cancelled = false;
		status = 'Loading workloads…';
		let timer: ReturnType<typeof setTimeout>;
		async function refresh() {
			const [serverList, groupList] = await Promise.allSettled([
				listServers(), admin ? listGroups() : Promise.resolve([])
			]);
			if (cancelled) return;
			servers = serverList.status === 'fulfilled' ? serverList.value : [];
			groups = groupList.status === 'fulfilled' ? groupList.value : [];
			status = [serverList.status === 'rejected' && 'Server list unavailable.',
				groupList.status === 'rejected' && 'Group list unavailable.'].filter(Boolean).join(' ');
			timer = setTimeout(refresh, SLOW_POLL_MS);
		}
		void refresh();
		return () => { cancelled = true; clearTimeout(timer); };
	});
	let dialog: HTMLDialogElement;
	let trigger: HTMLButtonElement;
	let search = $state<HTMLInputElement>();
	let origin: HTMLElement | null = null;
	const listId = $props.id();
	const mac = navigator.platform.startsWith('Mac');

	$effect(() => {
		if (opened && pendingId && !pending && !busy) {
			pendingId = '';
			status = 'That action is no longer available.';
			void tick().then(() => search?.focus());
		}
	});

	function open(caller = document.activeElement) {
		origin = caller instanceof HTMLElement && caller !== document.body ? caller : trigger;
		query = selected = pendingId = error = '';
		servers = [];
		groups = [];
		flushSync(() => { opened = true; });
		dialog.showModal();
		search?.focus();
	}

	async function choose(command: Command) {
		if (busy) return;
		if ('href' in command) {
			dialog.close();
			void goto(command.href);
		} else if ('url' in command) {
			busy = true;
			const copied = await writeClipboard(command.url, dialog);
			busy = false;
			if (copied) {
				dialog.close();
				flashToast('Endpoint URL copied', 'info');
			} else {
				status = 'Could not copy the endpoint URL.';
			}
		} else {
			pendingId = commandId(command);
			error = '';
			void tick().then(() => cancelButton?.focus());
		}
	}

	function navigate(event: KeyboardEvent) {
		if (event.isComposing || !results.length) return;
		if (event.altKey && !event.ctrlKey && !event.metaKey && /^Digit[1-9]$/.test(event.code)) {
			const shortcut = results[Number(event.code.slice(-1)) - 1];
			if (shortcut) { event.preventDefault(); void choose(shortcut); }
		} else if (event.key === 'Enter') {
			event.preventDefault();
			choose(results[index]);
		} else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
			event.preventDefault();
			const next = (index + (event.key === 'ArrowDown' ? 1 : -1) + results.length) % results.length;
			selected = commandId(results[next]);
			void tick().then(() => document.getElementById(listId + '-' + next)?.scrollIntoView?.({block: 'nearest'}));
		}
	}

	function shortcuts(event: KeyboardEvent) {
		if (event.defaultPrevented || event.isComposing) return;
		if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
			if (!dialog.open && document.querySelector('dialog[open]')) return;
			event.preventDefault();
			if (busy) return;
			if (dialog.open) dialog.close();
			else open();
		} else if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey) {
			if (document.querySelector('dialog[open]')) return;
			if (event.target instanceof HTMLElement && (event.target.isContentEditable || event.target.closest('input, textarea, select, [role=textbox]'))) return;
			const field = Array.from(document.querySelectorAll<HTMLInputElement>('main input[type=search]:enabled'))
				.find(el => !el.closest('[hidden], details:not([open])') && (el.checkVisibility?.() ?? true));
			if (field) { event.preventDefault(); field.focus(); }
		} else if (dialog.open && event.key === 'Escape') {
			event.preventDefault();
			if (!busy) dialog.close();
		}
	}
</script>

<svelte:window onkeydown={shortcuts} />

<button bind:this={trigger} type="button" aria-label="Jump to page" aria-haspopup="dialog" aria-keyshortcuts="Control+k Meta+k"
	class="nav-item top-bar-control gap-1 px-2 sm:px-3" onclick={() => open(trigger)}>
	<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
		<circle cx="10" cy="10" r="6.5" /><path d="m15 15 6 6" />
	</svg>
	<span class="hidden md:inline">Jump to</span><kbd class="hidden md:inline">{mac ? '⌘K' : 'Ctrl K'}</kbd>
</button>
<dialog bind:this={dialog} aria-label="Command palette" class="palette" oncancel={event => { if (busy) event.preventDefault(); }} onclose={() => {
	opened = false;
	(origin?.isConnected ? origin : trigger)?.focus();
}}>
	{#if opened}
		{#if pending && 'action' in pending}
			<div class="grid gap-4 p-4">
				<h2 class="text-base font-semibold">{pending.label}?</h2>
				<code class="text-xs text-ink-muted">{pending.server.slug}</code>
				{#if error}<p role="alert" class="text-sm text-state-failed">{error}</p>{/if}
				<div class="flex justify-end gap-2">
					<button type="button" bind:this={cancelButton} disabled={busy} class="rounded-lg border border-line px-3 py-1.5"
						onclick={() => { pendingId = ''; void tick().then(() => search?.focus()); }}>Cancel</button>
					{#if pending.action === 'restart'}
						<RestartButton target={{kind: 'server', id: pending.server.id}} bind:busy onrestarted={() => dialog?.close()} onerror={message => error = message} />
					{:else}
						<ServerActionButton server={pending.server} bind:busy onchange={() => dialog?.close()} onerror={message => error = message} />
					{/if}
				</div>
			</div>
		{:else}
			<div class="flex items-center gap-2 border-b border-line p-3">
				<input bind:this={search} type="search" role="combobox" aria-label="Search commands" aria-expanded="true" aria-autocomplete="list"
					aria-controls={listId} aria-activedescendant={results.length ? listId + '-' + index : undefined}
					value={query} oninput={e => { query = e.currentTarget.value; selected = ''; }} onkeydown={navigate} placeholder="Search servers, groups, pages or actions" class="min-w-0 flex-1 rounded-lg border border-line bg-surface-2 px-3 py-2 text-ink" />
				<button type="button" class="rounded-lg px-2 py-2 text-sm" aria-label="Close command palette" disabled={busy} onclick={() => dialog.close()}>Esc</button>
			</div>
			<p role="status" class="px-4 py-2 text-xs text-ink-muted">{status || (results.length ? results.length + (results.length === 1 ? ' result' : ' results') : 'No matching commands')}</p>
			<div id={listId} role="listbox" aria-label="Commands" class="min-h-0 max-h-[54dvh] overflow-y-auto px-2 pb-2">
				{#each results as command, i (commandId(command))}
					<button type="button" role="option" aria-selected={i === index} aria-keyshortcuts={i < 9 ? `Alt+${i+1}` : undefined} id={listId + '-' + i} tabindex="-1"
						class="option" onclick={() => choose(command)}>
						<span class="min-w-0"><strong class="block break-words">{command.label}</strong><small>{command.detail}</small></span>
						{#if i < 9}<kbd aria-hidden="true">{mac ? '⌥' : 'Alt+'}{i+1}</kbd>{:else if i === index}<kbd aria-hidden="true">↵</kbd>{/if}
					</button>
				{/each}
			</div>
			<p class="border-t border-line px-4 py-2 text-xs text-ink-muted">↑ ↓ to select · Enter to run · / for page search</p>
		{/if}
	{/if}
</dialog>

<style>
	.palette { position: fixed; inset: 12dvh 0 auto; margin: 0 auto; width: min(36rem, calc(100vw - 1.5rem)); max-height: 76dvh;
		border: 1px solid var(--color-line-strong); border-radius: var(--radius-card); background: var(--color-surface); color: var(--color-ink); padding: 0; }
	.palette[open] { display: flex; flex-direction: column; }
	.option { display: flex; align-items: center; justify-content: space-between; width: 100%; gap: .75rem;
		border-radius: .5rem; padding: .45rem .65rem; text-align: left; font-size: .875rem; }
	.option:hover, .option[aria-selected="true"] { background: var(--color-surface-2); }
	.option[aria-selected="true"] { outline: 1px solid var(--color-line-strong); outline-offset: -1px; }
	.option small, .option kbd { color: var(--color-ink-muted); }
	.palette::backdrop { background: var(--color-scrim); }
</style>
