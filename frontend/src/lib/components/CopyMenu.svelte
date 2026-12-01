<script lang="ts">
	import { writeClipboard } from '#lib/clipboard.js';
	import { getConsole } from '#lib/consoleAuth.js';
	import { installOptions, INSTALL_GROUP_ORDER, type InstallOption } from '#lib/install.js';
	import RecipeMenu from './RecipeMenu.svelte';
	import type { ServerSummary } from '#lib/types.js';

	let {
		server,
		align = 'start'
	}: {
		server: ServerSummary;
		/** Which edge of the trigger the panel lines up with. */
		align?: 'start' | 'end';
	} = $props();

	const panelId = $props.id();

	const shell = getConsole();
	const all = $derived(installOptions(server, shell?.readControlPlaneEnforced()));
	// The bare endpoint URL is what most people want, so it leads the menu on its own
	// rather than trailing the client list under "Generic".
	const direct = $derived(all.filter((o) => o.group === 'Generic' && o.kind === 'url'));
	const options = $derived(all.filter((o) => !direct.includes(o)));
	// Bucket options by group, preserving the canonical group order and dropping
	// any group with no options for this server.
	const groups = $derived(
		INSTALL_GROUP_ORDER.map((group) => ({
			group,
			items: options.filter((o) => o.group === group)
		})).filter((g) => g.items.length > 0)
	);

	let open = $state(false);
	let copied = $state<string | null>(null); // label of the last-copied option
	let copiedTimer: ReturnType<typeof setTimeout> | undefined;
	let root = $state<HTMLElement>();
	let trigger = $state<HTMLButtonElement>();
	let panel = $state<HTMLElement>();
	const viewportMargin = 12;
	let horizontalShift = $state(0);

	// Where the panel opens and how tall it may be. The menu can be long (many
	// clients), so a fixed upward open clips above the viewport for cards near the
	// top of the window. Measure the space above/below the trigger and open toward
	// whichever side has more room, capping the height to fit (the panel scrolls).
	let placement = $state<'up' | 'down'>('up');
	let maxH = $state(448); // px; 28rem default

	function measure() {
		if (!trigger || typeof window === 'undefined') return;
		const rect = trigger.getBoundingClientRect();
		// The app header stays above page menus as the page scrolls. A modal
		// lives in the browser's top layer and can use the whole viewport.
		const header = trigger.closest('dialog[open]') ? null : document.querySelector('header.sticky');
		const visibleTop = Math.max(0, header?.getBoundingClientRect().bottom ?? 0);
		const spaceAbove = rect.top - visibleTop - viewportMargin;
		const spaceBelow = window.innerHeight - rect.bottom - viewportMargin;
		// Prefer opening upward (the trigger usually sits at a card's bottom), but
		// flip down when there's meaningfully more room below.
		if (spaceAbove >= spaceBelow) {
			placement = 'up';
			maxH = Math.max(0, Math.min(448, spaceAbove));
		} else {
			placement = 'down';
			maxH = Math.max(0, Math.min(448, spaceBelow));
		}

		if (root && panel) {
			const anchor = root.getBoundingClientRect();
			const width = panel.getBoundingClientRect().width;
			const left = align === 'start' ? anchor.left : anchor.right - width;
			const rightLimit = document.documentElement.clientWidth - width - viewportMargin;
			horizontalShift = Math.max(viewportMargin, Math.min(left, rightLimit)) - left;
		}
	}

	function toggle() {
		if (!open) {
			measure();
			trigger?.focus({ preventScroll: true });
		}
		open = !open;
	}

	async function copy(opt: InstallOption) {
		const container = root?.closest<HTMLElement>('dialog[open]') ?? document.body;
		if (!(await writeClipboard(opt.value, container))) return;
		copied = opt.label;
		clearTimeout(copiedTimer);
		copiedTimer = setTimeout(() => (copied = null), 1600);
	}

	// Keep Escape local so a surrounding menu stays open when this panel closes.
	$effect(() => {
		if (!open) return;
		measure();
		const menu = root;
		const onPointer = (e: PointerEvent) => {
			if (e.target instanceof Node && !menu?.contains(e.target)) open = false;
		};
		const onKey = (e: KeyboardEvent) => {
			if (e.key !== 'Escape') return;
			e.preventDefault();
			e.stopPropagation();
			open = false;
			trigger?.focus({ preventScroll: true });
		};
		menu?.addEventListener('keydown', onKey);
		// Keep the panel within the viewport as the page scrolls or resizes, but
		// coalesce to one measure per frame: measure() reads getBoundingClientRect,
		// so calling it on every scroll event would thrash layout.
		let frameId: number | null = null;
		const onReflow = () => {
			if (frameId === null) {
				frameId = requestAnimationFrame(() => {
					frameId = null;
					measure();
				});
			}
		};
		const id = setTimeout(() => {
			document.addEventListener('pointerdown', onPointer);
			window.addEventListener('resize', onReflow);
			window.addEventListener('scroll', onReflow, true);
		}, 0);
		return () => {
			clearTimeout(id);
			if (frameId !== null) cancelAnimationFrame(frameId);
			document.removeEventListener('pointerdown', onPointer);
			menu?.removeEventListener('keydown', onKey);
			window.removeEventListener('resize', onReflow);
			window.removeEventListener('scroll', onReflow, true);
		};
	});
</script>

{#snippet item(opt: InstallOption)}
	<button
		type="button"
		onclick={() => copy(opt)}
		class="flex w-full items-start justify-between gap-3 px-3 py-2 text-left text-sm text-[var(--color-ink-muted)] transition hover:bg-[var(--color-surface-2)] hover:text-[var(--color-ink)]"
	>
		<span class="flex min-w-0 items-start gap-2">
			<span
				class="mt-0.5 inline-block w-8 shrink-0 font-mono text-[11px] tracking-wide text-[var(--color-ink-dim)] uppercase"
			>
				{opt.kind}
			</span>
			<span class="min-w-0">
				<span class="block truncate">{opt.label}</span>
				{#if opt.hint}
					<span class="block text-[11px] leading-tight text-[var(--color-ink-dim)]">{opt.hint}</span>
				{/if}
			</span>
		</span>
		{#if copied === opt.label}
			<span class="mt-0.5 inline-flex shrink-0 items-center gap-1 text-xs font-medium text-[var(--color-accent)]">
				<svg
					class="size-3.5"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="2.5"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<path d="M20 6 9 17l-5-5" />
				</svg>
				Copied
			</span>
		{/if}
	</button>
{/snippet}


<div class="relative" bind:this={root}>
	<button
		type="button"
		bind:this={trigger}
		onclick={toggle}
		disabled={all.length === 0}
		aria-expanded={open}
		aria-controls={panelId}
		class="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-1.5 text-xs font-medium text-[var(--color-ink-muted)] transition active:translate-y-px enabled:hover:border-[var(--color-line-strong)] enabled:hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-40"
	>
		<svg
			class="size-3.5"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			stroke-width="2"
			stroke-linecap="round"
			stroke-linejoin="round"
			aria-hidden="true"
		>
			<rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
			<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
		</svg>
		<span>Add to client</span>
		<svg
			class="size-3 transition-transform"
			class:rotate-180={open}
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			stroke-width="2.5"
			stroke-linecap="round"
			stroke-linejoin="round"
			aria-hidden="true"
		>
			<path d="m6 9 6 6 6-6" />
		</svg>
	</button>

	{#if open}
		<!-- Opens toward whichever side has room (measured on open); height is capped
		     to the viewport so a long list never spills off-screen. -->
		<div
			id={panelId}
			bind:this={panel}
			class="absolute z-30 w-72 overflow-y-auto rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-elevated)] py-1"
			class:left-0={align === 'start'}
			class:right-0={align === 'end'}
			class:bottom-full={placement === 'up'}
			class:mb-1.5={placement === 'up'}
			class:top-full={placement === 'down'}
			class:mt-1.5={placement === 'down'}
			style:max-height={`${maxH}px`}
			style:max-width={`calc(100vw - ${2 * viewportMargin}px)`}
			style:translate={`${horizontalShift}px 0`}
		>
			{#each direct as opt (opt.label)}
				{@render item(opt)}
			{/each}
			{#each groups as { group, items } (group)}
				<p
					class="mt-1 px-3 pt-1.5 pb-0.5 text-[11px] font-semibold tracking-wider text-[var(--color-ink-dim)] uppercase"
				>
					{group}
				</p>
				{#each items as opt (opt.label)}
					{@render item(opt)}
				{/each}
			{/each}
			{#if server.urls.mcp}
				<RecipeMenu target={server.id} endpoint={server.urls.mcp} {item} />
			{/if}
		</div>
	{/if}
</div>
