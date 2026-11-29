<script lang="ts">
	import type { Row, WorkflowStep } from '#lib/publication.js';

	let { nodes, steps, change }: { nodes: Row[]; steps: WorkflowStep[]; change: (rows: Row[]) => void } = $props();

	function add() {
		let n = nodes.length + 1;
		while (nodes.some(node => node.id === `step-${n}` || node.source === `step-${n}`)) n++;
		change([...nodes, { id: `step-${n}`, source: nodes.at(-1)?.id ?? '', step: steps[0].id, prefix: '' }]);
	}

	function edit(index: number, field: string, value: string) {
		change(nodes.map((node, i) => i === index ? { ...node, [field]: value } : node));
	}
</script>

<fieldset class="grid gap-3">
	<legend class="font-semibold">Workflow steps</legend>
	{#if nodes.length}
		<ol aria-label="Workflow graph" class="grid gap-1 rounded-lg border border-[var(--color-line)] p-3">
			{#each nodes as node}
				{@const descriptor = steps.find(s => s.id === node.step)}
				<li class="flex flex-wrap items-center gap-x-3">
					<strong>{node.source || 'Input'} → {node.id}</strong>
					<code>{node.step}</code>
					<span>{descriptor ? `${descriptor.input} → ${descriptor.output}` : 'Step unavailable'}</span>
				</li>
			{/each}
		</ol>
	{/if}
	{#each nodes as node, i}
		<fieldset class="grid gap-2 rounded-lg border border-[var(--color-line)] p-3">
			<legend>{node.id}</legend>
			<label>Input from
				<select value={node.source} onchange={e => edit(i, 'source', e.currentTarget.value)}>
					<option value="">Workflow input</option>
					{#if node.source && !nodes.some(n => n.id === node.source)}
						<option value={node.source}>Missing node · {node.source}</option>
					{/if}
					{#each nodes.filter(n => n.id !== node.id) as other}<option value={other.id}>{other.id}</option>{/each}
				</select>
			</label>
			<label>Formatter
				<select value={node.step} onchange={e => edit(i, 'step', e.currentTarget.value)}>
					{#if !steps.some(s => s.id === node.step)}<option value={node.step}>Unavailable · {node.step}</option>{/if}
					{#each steps as step}<option value={step.id}>{step.id}</option>{/each}
				</select>
			</label>
			<label>Prefix
				<input class="rounded border p-2" aria-label={`Prefix for ${node.id}`} value={String(node.prefix)}
					oninput={e => edit(i, 'prefix', e.currentTarget.value)} />
			</label>
			<button class="justify-self-start" onclick={() => change(nodes.filter((_, index) => index !== i))}>Remove step</button>
		</fieldset>
	{/each}
	<button class="justify-self-start rounded border px-3 py-1" disabled={!steps.length || nodes.length >= 32} onclick={add}>Add step</button>
</fieldset>
