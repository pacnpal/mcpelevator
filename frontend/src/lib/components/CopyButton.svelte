<script lang="ts">
	import { writeClipboard } from '#lib/clipboard.js';

	let {
		value,
		label,
		kind = 'URL',
		text,
		iconOnly = false,
		oncopied
	}: {
		value: string | null;
		/** Which endpoint or client this is, for the accessible name. */
		label: string;
		kind?: 'URL' | 'command' | 'configuration' | 'token';
		/** Visible button text; defaults to `label`. */
		text?: string;
		iconOnly?: boolean;
		oncopied?: (value: string) => void;
	} = $props();

	let result = $state<'copied' | 'failed' | null>(null);
	let timer: ReturnType<typeof setTimeout> | undefined;

	const disabled = $derived(!value);
	const feedback = $derived(
		result === 'copied' ? `${label} ${kind} copied`
			: result === 'failed' ? `Could not copy ${label} ${kind}` : null
	);

	async function copy(event: MouseEvent & { currentTarget: HTMLButtonElement }) {
		if (!value) return;
		const container = event.currentTarget.closest<HTMLElement>('dialog[open]') ?? document.body;
		const copiedValue = value;
		result = (await writeClipboard(copiedValue, container)) ? 'copied' : 'failed';
		if (result === 'copied') oncopied?.(copiedValue);
		clearTimeout(timer);
		timer = setTimeout(() => (result = null), 1400);
	}

	$effect(() => () => clearTimeout(timer));
</script>

<button
	type="button"
	onclick={copy}
	{disabled}
	aria-label={value ? `Copy ${label} ${kind}` : `${label} ${kind} unavailable`}
	title={iconOnly && value ? feedback ?? `Copy ${label} ${kind}` : value ?? `${label} ${kind} unavailable`}
	class="group inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] {iconOnly ? 'size-8 justify-center' : 'px-2.5 py-1.5'} text-xs font-medium text-[var(--color-ink-muted)] transition active:translate-y-px enabled:hover:border-[var(--color-line-strong)] enabled:hover:text-[var(--color-ink)] disabled:cursor-not-allowed disabled:opacity-40"
>
	{#if result === 'copied'}
		<svg
			class="size-3.5 text-[var(--color-accent)]"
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
		{#if !iconOnly}<span class="text-[var(--color-accent)]">Copied</span>{/if}
	{:else if result === 'failed' && iconOnly}
		<svg class="size-3.5 text-state-failed" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
			<circle cx="12" cy="12" r="9" />
			<path d="M12 8v5m0 3h.01" />
		</svg>
	{:else}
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
		{#if !iconOnly}<span>{result === 'failed' ? 'Copy failed' : (text ?? label)}</span>{/if}
	{/if}
</button>
<span class="sr-only" aria-live="polite">{feedback}</span>
