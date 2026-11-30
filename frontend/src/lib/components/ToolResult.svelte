<script lang="ts">
	import { SvelteMap } from 'svelte/reactivity';

	import { ApiError } from '#lib/api.js';
	import {
		readToolArtifact,
		type ResourceContent,
		type ResourcePreview
	} from '#lib/tool-artifacts.js';
	import type { ToolCallResult } from '#lib/types.js';

	let { serverId, result }: { serverId: string; result: ToolCallResult } = $props();

	type ReadState = { busy: true } | { preview: ResourcePreview } | { error: string; expired: boolean };

	const reads = new SvelteMap<string, ReadState>();

	const maxPreviewBytes = 512 * 1024;
	const maxTextLength = 32_768;

	function boundedText(text: string): string {
		return text.length > maxTextLength
			? `${text.slice(0, maxTextLength)}\n… (preview truncated)`
			: text;
	}

	// A static two-run preview is data only. Limit both the series and labels
	// before rendering metadata supplied by an MCP publisher.
	function runPlot(meta: unknown) {
		if (!meta || typeof meta !== 'object' || !('mcpelevator.io/run-plot' in meta)) return;
		const plot = meta['mcpelevator.io/run-plot'];
		if (!plot || typeof plot !== 'object' || !('units' in plot) ||
			(plot.units !== 'ms' && plot.units !== 's')) return;
		if (!('labels' in plot) || !Array.isArray(plot.labels) || plot.labels.length !== 2 ||
			!plot.labels.every(label => typeof label === 'string' && label.length <= 64)) return;
		if (!('values' in plot) || !Array.isArray(plot.values) || plot.values.length !== 2 ||
			!plot.values.every(value => Number.isFinite(value) && value >= 0)) return;
		return { labels: plot.labels, values: plot.values, units: plot.units,
			max: Math.max(...plot.values) || 1 };
	}

	function imagePreview(mime: unknown, data: unknown): { src: string } | { message: string } {
		if (mime !== 'image/png' && mime !== 'image/jpeg') {
			const format = typeof mime === 'string' ? boundedText(mime) : 'unknown';
			return { message: `Unsupported preview format: ${format}` };
		}
		if (typeof data !== 'string') return { message: 'Image preview unavailable.' };
		if (base64Size(data) > maxPreviewBytes) {
			return { message: 'Image exceeds the preview limit.' };
		}
		if (!data || !isBase64(data)) {
			return { message: 'Image preview unavailable.' };
		}
		return { src: `data:${mime};base64,${data}` };
	}

	function base64Size(data: string): number {
		const padding = data.endsWith('==') ? 2 : Number(data.endsWith('='));
		return (data.length * 3) / 4 - padding;
	}

	function isBase64(data: string): boolean {
		return data.length % 4 === 0 && /^(?:[A-Za-z0-9+/]+={0,2})?$/.test(data);
	}

	function isDownloadable(item: ResourceContent): boolean {
		return typeof item.blob === 'string'
			? base64Size(item.blob) <= maxPreviewBytes && isBase64(item.blob)
			: typeof item.text === 'string' && item.text.length <= maxTextLength;
	}

	const exportExtensions = new Map([
		['text/plain', 'txt'],
		['text/csv', 'csv'],
		['application/json', 'json']
	]);

	function downloadExport(item: ResourceContent) {
		const bytes = typeof item.blob === 'string'
			? Uint8Array.from(atob(item.blob), (character) => character.charCodeAt(0))
			: item.text ?? '';
		const objectURLs = URL;
		const url = objectURLs.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
		const anchor = document.createElement('a');
		anchor.href = url;
		anchor.download = `tool-export.${exportExtensions.get(item.mime_type ?? '') ?? 'bin'}`;
		anchor.click();
		setTimeout(() => objectURLs.revokeObjectURL(url), 1000);
	}

	const artifactKinds = new Map([
		['source', 'Source'],
		['preview', 'Derived preview'],
		['export', 'Export']
	]);

	async function openResource(handle: string, label: string, expectedUri?: string) {
		const read = reads.get(handle);
		if (read && 'busy' in read) return;
		reads.set(handle, { busy: true });
		try {
			const preview = await readToolArtifact(serverId, handle);
			if (
				expectedUri &&
				(preview.uri !== expectedUri || preview.contents.some((item) => item.uri !== expectedUri))
			) {
				reads.set(handle, { error: `${label} unavailable.`, expired: false });
				return;
			}
			reads.set(handle, { preview });
		} catch (error) {
			// Keep the exact and current reads independent. The error body may contain
			// upstream text and is never needed to present either result.
			reads.set(handle, {
				error: `${label} unavailable.`,
				expired: error instanceof ApiError && error.status === 410
			});
		}
	}
</script>

{#snippet preview(text: string)}
	<pre
		class="m-0 max-h-72 overflow-auto rounded-md border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2 font-mono text-xs leading-relaxed whitespace-pre-wrap text-[var(--color-ink)]">{boundedText(text)}</pre>
{/snippet}

{#snippet resourceAction(handle: string, title: string, label: string, isExport = false, expectedUri?: string)}
	{@const read = reads.get(handle)}
	<button
		type="button"
		onclick={() => openResource(handle, label, expectedUri)}
		disabled={read !== undefined && 'busy' in read}
		class="my-1 w-fit rounded-md border border-[var(--color-line)] px-2 py-1 font-medium text-[var(--color-ink)] hover:border-[var(--color-line-strong)] disabled:opacity-50"
	>
		{title}
	</button>
	{#if read && 'busy' in read}
		<p role="status">Reading…</p>
	{:else if read && 'error' in read}
		<p class="break-all" role="status">{read.error}{read.expired ? ' This link has expired.' : ''}</p>
	{:else if read && 'preview' in read}
		{#each read.preview.contents as item}
			{#if !isExport && typeof item.text === 'string'}
				{@render preview(item.text)}
			{:else if !isExport}
				{@const image = imagePreview(item.mime_type, item.blob)}
				{#if 'src' in image}
					<img src={image.src} alt={label} class="max-h-72 max-w-full rounded-md object-contain" />
				{:else}
					<p>{image.message}</p>
				{/if}
			{:else}
				<p>{item.mime_type ?? 'Unknown format'}</p>
			{/if}
			{#if isExport && !read.preview.truncated && isDownloadable(item)}
				<button
					type="button"
					onclick={() => downloadExport(item)}
					class="my-1 w-fit rounded-md border border-[var(--color-line)] px-2 py-1 font-medium hover:border-[var(--color-line-strong)]"
				>Download export</button>
			{/if}
		{/each}
		{#if read.preview.truncated}
			<p>Resource preview truncated.</p>
		{/if}
	{/if}
{/snippet}

{#each result.content as block}
	{#if block.type === 'text' && typeof block.text === 'string'}
		{@const plot = runPlot(block.meta)}
		{@render preview(block.text)}
		{#if plot}
			<figure class="min-w-0 rounded-md border border-[var(--color-line)] p-3 text-xs">
				<figcaption class="mb-2 font-medium">Run durations</figcaption>
				{#each plot.labels as label, i}
					<div class="mb-1 flex items-center gap-2">
						<span class="min-w-0 flex-1 break-all">{label}</span>
						<meter class="w-1/3" aria-label={label} min="0" max={plot.max} value={plot.values[i]}></meter>
						<span>{plot.values[i]} {plot.units}</span>
					</div>
				{/each}
			</figure>
		{/if}
	{:else if block.type === 'image'}
		{@const image = imagePreview(block.mime_type ?? block.mimeType, block.data)}
		{#if 'src' in image}
			<img src={image.src} alt="Tool result" class="max-h-72 max-w-full self-start rounded-md object-contain" />
		{:else}
			<p class="text-xs text-[var(--color-ink-muted)]">{image.message}</p>
		{/if}
	{:else if block.type === 'resource_link' && typeof block.uri === 'string'}
		{@const artifact = block.artifact as Record<string, unknown> | undefined}
		{@const revision = typeof artifact?.revision === 'string' ? boundedText(artifact.revision) : null}
		{@const label = revision ? `Revision ${revision}` : 'Resource'}
		{@const uri = typeof artifact?.uri === 'string' ? artifact.uri : block.uri}
		{@const kind = typeof artifact?.kind === 'string' ? artifactKinds.get(artifact.kind) : undefined}
		<section class="min-w-0 rounded-md border border-[var(--color-line)] px-2.5 py-2 text-xs">
			<h4 class="font-medium">{typeof block.name === 'string' ? boundedText(block.name) : 'Resource'}</h4>
			{#if kind}<p class="text-[var(--color-ink-muted)]">{kind}</p>{/if}
			<p class="break-all font-mono text-[var(--color-ink-muted)]">{boundedText(uri)}</p>
			<p class="break-all text-[var(--color-ink-muted)]">{revision ? label : 'Revision unknown'}</p>
			{#if typeof artifact?.handle === 'string'}
				{@render resourceAction(
					artifact.handle,
					kind === 'Source' && block.name === 'Cited notebook cells' ? 'Open cited cells' :
						revision ? `Open revision ${revision}` : 'Open resource',
					label,
					kind === 'Export',
					uri
				)}
			{/if}
			{#if typeof artifact?.current_handle === 'string' && artifact.current_handle !== artifact.handle}
				<div class="mt-1 border-t border-[var(--color-line)] pt-1">
					{@render resourceAction(artifact.current_handle, 'Open current notebook', 'Current notebook')}
				</div>
			{/if}
		</section>
	{:else}
		{@render preview(JSON.stringify(block, null, 2))}
	{/if}
{/each}

{#if result.structured_content}
	{@render preview(JSON.stringify(result.structured_content, null, 2))}
{/if}
