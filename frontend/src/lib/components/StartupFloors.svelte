<script lang="ts">
	import { startupPhaseLabel, startupProgress } from '#lib/startup.js';
	import type { StartupFloor, StartupStatus } from '#lib/types.js';

	let { status, compact = false }: { status: StartupStatus; compact?: boolean } = $props();
	const names: Record<StartupFloor, string> = {
		checkout: 'Checkout', setup: 'Setup', bridge: 'Bridge', readiness: 'Readiness', health: 'Health', ready: 'Ready'
	};
	const progress = $derived(startupProgress(status));
	const retrying = $derived(status.phase === 'retry_wait');
</script>

<div class="indicator" class:compact>
	<p class="caption">
		<strong class:retrying>{startupPhaseLabel(status.phase)}</strong>
		{#if progress.current >= 0}<span class="sr-only">, {progress.position}</span>{/if}
		{#if progress.attempt}
			<span class="attempt">
				{#if retrying}Attempt {status.attempt} of {status.max_attempts} failed
				{:else if compact}<span aria-hidden="true">attempt {status.attempt}/{status.max_attempts}</span><span class="sr-only">{progress.attempt}</span>
				{:else}Attempt {status.attempt} of {status.max_attempts}{/if}
			</span>
		{/if}
	</p>
	{#if progress.floors.length}
		<ol aria-label="Startup floors">
			{#each progress.floors as floor, i (floor)}
				<li class:past={progress.current >= 0 && i < progress.current} aria-current={i === progress.current ? 'step' : undefined}
					aria-label={names[floor]} title={names[floor]}>
					{#if i === progress.current}<span aria-hidden="true">▲</span>{/if}
					{floor === 'ready' ? 'R' : compact ? i + 1 : names[floor]}
				</li>
			{/each}
		</ol>
	{/if}
</div>

<style>
	.indicator { display: grid; gap: .5rem; min-width: 0; }
	.caption { display: flex; align-items: baseline; flex-wrap: wrap; gap: .15rem .65rem; font-size: .875rem; }
	.retrying { border: 1px dashed var(--color-state-starting); border-radius: .25rem; padding: .1rem .35rem; }
	.attempt { color: var(--color-ink-muted); font-size: .75rem; font-variant-numeric: tabular-nums; }
	ol { display: flex; flex-wrap: wrap; gap: .25rem; list-style: none; margin: 0; padding: 0; }
	li { display: inline-flex; align-items: center; justify-content: center; gap: .25rem; padding: .2rem .5rem;
		border: 1px solid var(--color-line-strong); border-radius: .25rem; color: var(--color-ink-muted);
		font: 600 .75rem/1.2 var(--font-mono, monospace); }
	li.past { border-color: transparent; background: var(--color-surface-2); color: var(--color-ink-dim); }
	li[aria-current="step"] { color: var(--color-accent-ink); background: var(--color-accent); border-color: var(--color-accent); }
	.compact { gap: .25rem; margin-top: .25rem; }
	.compact .caption { font-size: .75rem; gap: .1rem .35rem; }
	.compact ol { gap: .125rem; }
	.compact li { padding: .125rem .2rem; gap: .1rem; font-size: .6875rem; }
</style>
