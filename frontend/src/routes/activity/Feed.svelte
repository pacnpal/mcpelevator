<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage, request } from '#lib/api.js';
	import { SLOW_POLL_MS } from '#lib/startup.js';

	const LIVE_WINDOW = 100;

	type Event = {
		id: string; cursor: number; label: string; category: string; occurred_at: string;
		server_id: string | null; server_name: string | null; subject_id: string | null;
	};
	type Page = { events: Event[]; next_before: number | null; scope_key: string };
	let { server, category, href }: {
		server: string; category: string; href: (category: string, server: string) => string
	} = $props();
	let events = $state<Event[]>([]);
	let loading = $state(true);
	let error = $state('');
	let now = $state(Date.now());
	const descriptions: Record<string, string> = {
		lifecycle: 'Server starts, stops, idle transitions and wakes appear here.',
		health: 'Failures, unhealthy checks and recoveries appear here.',
		config: 'Configuration saves appear here.',
		access: 'User and token changes appear here.'
	};
	const absolute = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
	const relative = new Intl.RelativeTimeFormat(undefined);

	function age(iso: string) {
		const minutes = Math.round((Date.parse(iso) - now) / 60000);
		if (minutes === 0) return 'Just now';
		if (Math.abs(minutes) < 60) return relative.format(minutes, 'minute');
		const hours = Math.round(minutes / 60);
		return Math.abs(hours) < 24 ? relative.format(hours, 'hour') : relative.format(Math.round(hours / 24), 'day');
	}

	let before = $state<number | null>(null);
	let loadingOlder = $state(false);
	let refreshing = $state(false);
	let scope: string | undefined;
	const controller = new AbortController();

	function read(before: number | null, after: number | null) {
		const query = new URLSearchParams();
		if (server) query.set('server_id', server);
		if (category) query.set('category', category);
		if (before !== null) query.set('before', String(before));
		if (after !== null) query.set('after', String(after));
		return request<Page>('/activity?' + query, { signal: controller.signal });
	}

	function ordered(rows: Event[]) {
		const unique = new Map(rows.map(event => [event.id, event]));
		return [...unique.values()].sort((a, b) => b.cursor - a.cursor);
	}

	function changedScope(page: Page) {
		const changed = scope !== undefined && scope !== page.scope_key;
		scope = page.scope_key;
		if (changed) {
			events = [];
			before = null;
		}
		return changed;
	}

	async function refresh() {
		now = Date.now();
		if (refreshing || loadingOlder) return;
		refreshing = true;
		try {
			let head: number | null = events.at(0)?.cursor ?? null;
			let page = await read(null, head);
			if (changedScope(page) && head !== null) {
				head = null;
				page = await read(null, null);
				changedScope(page);
			}
			if (head === null) {
				before = page.next_before;
				if (page.events.length) events = page.events;
			} else if (page.events.length) {
				// Only an explicit older-page request expands the automatic window.
				const capacity = Math.max(LIVE_WINDOW, events.length);
				const incoming = [...page.events];
				while (page.next_before !== null && incoming.length < capacity) {
					page = await read(page.next_before, head);
					if (changedScope(page)) return;
					incoming.push(...page.events);
				}
				// A burst larger than the window leaves a gap before the old rows.
				// Resume from the last displayed cursor to reach every trimmed row.
				const gap = page.next_before !== null;
				const rows = ordered(gap ? incoming : [...incoming, ...events]);
				events = rows.slice(0, capacity);
				if (gap || rows.length > capacity) before = events.at(-1)!.cursor;
			}
			error = '';
		} catch (err) {
			if (!controller.signal.aborted) error = errorMessage(err);
		} finally {
			loading = false;
			refreshing = false;
		}
	}

	async function older() {
		if (before === null || loadingOlder || refreshing) return;
		loadingOlder = true;
		try {
			const page = await read(before, null);
			if (changedScope(page)) return;
			if (page.events.length) events = ordered([...events, ...page.events]);
			before = page.next_before;
			error = '';
		} catch (err) {
			if (!controller.signal.aborted) error = errorMessage(err);
		} finally {
			loadingOlder = false;
		}
	}

	onMount(() => {
		void refresh();
		const timer = window.setInterval(refresh, SLOW_POLL_MS);
		return () => {
			window.clearInterval(timer);
			controller.abort();
		};
	});
</script>

{#if server}
	<div class="flex flex-wrap items-center gap-3 text-sm">
		<span class="break-all text-ink-muted">Server · {events[0]?.server_name || server}</span>
		<a href={href(category, '')} class="text-accent underline">Show all servers</a>
	</div>
{/if}
{#if error}
	<p role="alert" class="text-sm text-state-failed">{error}</p>
{/if}
{#if loading}
	<p role="status" class="text-sm text-ink-muted">Loading activity…</p>
{:else if events.length}
	<ol aria-label="Activity events" class="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
		{#each events as event (event.id)}
			<li class="grid gap-2 px-4 py-3 sm:grid-cols-[1fr_auto]">
				<div class="grid min-w-0 gap-1">
					<span class="text-xs font-medium capitalize text-ink-muted">{event.category}</span>
					<strong class="text-sm font-semibold">{event.label}</strong>
					{#if event.server_id}
						<a class="w-fit break-all text-sm text-accent underline" href={href(category, event.server_id)}>{event.server_name || event.server_id}</a>
					{:else if event.subject_id}
						<span class="break-all font-mono text-xs text-ink-muted">{event.subject_id}</span>
					{/if}
				</div>
				<div class="grid content-start gap-1 text-xs text-ink-muted sm:text-right">
					<span>{age(event.occurred_at)}</span>
					<time datetime={event.occurred_at}>{absolute.format(Date.parse(event.occurred_at))}</time>
				</div>
			</li>
		{/each}
	</ol>
	{#if before !== null}
		<button type="button" onclick={older} disabled={loadingOlder || refreshing}
			class="justify-self-start rounded-lg border border-line bg-surface px-3 py-2 text-sm font-medium">
			{loadingOlder ? 'Loading older events…' : 'Load older events'}
		</button>
	{/if}
{:else if !error}
	<div class="rounded-xl border border-dashed border-line bg-surface p-6">
		<h2 class="font-semibold">No activity {category || server ? 'matches these filters' : 'yet'}</h2>
		<p class="mt-1 text-sm text-ink-muted">{descriptions[category] || 'Events appear here when servers change state or their configuration is saved.'}</p>
	</div>
{/if}
