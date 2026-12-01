<script lang="ts">
	import BlueprintRehearsal from './BlueprintRehearsal.svelte';
	import PublicationSkills from './PublicationSkills.svelte';
	import WorkflowGraph from './WorkflowGraph.svelte';
	import ProcedureTemplate from './ProcedureTemplate.svelte';
	import ProcedureSteps from './ProcedureSteps.svelte';
	import { onMount, untrack } from 'svelte';
	import { guardServerDraft } from '#lib/serverEditGuard.js';
	import { goto } from '$app/navigation';
	import { errorMessage, listServers } from '#lib/api.js';
	import { label, submit, type AuthoringInput, type Edit, type Blueprint, type Plan, type Row, type RowProperty, type Scalar, type Simple } from '#lib/publication.js';

	let { blueprint, initial = {}, edit, workspace = '' }: { workspace?: string; blueprint: Blueprint; initial?: AuthoringInput; edit?: Edit } = $props();
	let values = $state<AuthoringInput>(untrack(() => {
		const { properties, required } = blueprint.inputSchema;
		const defaults = Object.fromEntries(required.map(name => {
			const rule = properties[name];
			return [name, rule.type === 'array' ? [] : scalarDefault(rule)];
		}));
		return { ...defaults, ...structuredClone($state.snapshot(initial)) };
	}));
	let plan = $state<Plan | null>(null);
	let imports = $state(0);
	let target = $state(untrack(() => workspace));
	const snapshot = () => JSON.stringify([values, target]);
	let published = untrack(snapshot);
	guardServerDraft({ leaving: () => Boolean(edit) && snapshot() !== published });
	let targets = $state<{id: string; name: string}[]>([]);
	onMount(async () => {
		if (blueprint.notebookProvider && !workspace) {
			try { targets = await listServers(); } catch (cause) { error = errorMessage(cause); }
		}
	});
	let busy = $state(false);
	let error = $state('');

	function scalarDefault(rule: Simple): Scalar {
		if (rule.type === 'boolean') return false;
		if (rule.type === 'integer') return 0;
		return '';
	}

	function rows(key: string): Row[] {
		const value = values[key];
		return Array.isArray(value) ? value : [];
	}

	function addRow(key: string, properties: Record<string, RowProperty>) {
		const row = Object.fromEntries(Object.entries(properties).map(([name, rule]) =>
			[name, rule.type === 'object' ? {} : scalarDefault(rule)]
		));
		values[key] = [...rows(key), row];
		plan = null;
	}

	async function review() {
		if (busy) return;
		busy = true;
		error = '';
		plan = null;
		try {
			plan = await submit<Plan>(blueprint.id, 'preview', {
				input: edit?.restore ? {} : values,
				edit,
				...(blueprint.notebookProvider && target && !edit?.restore ? { target } : {})
			});
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}

	async function create() {
		if (busy || !plan?.preview_id) return;
		busy = true;
		error = '';
		try {
			const submitted = snapshot();
			const result = await submit<{ id: string }>(blueprint.id, 'commit', { preview_id: plan.preview_id });
			published = submitted;
			await goto(`/server/${result.id}${plan.detached?.required_env.length ? '/edit' : ''}`);
		} catch (err) {
			error = errorMessage(err);
		} finally {
			busy = false;
		}
	}
</script>

{#snippet field(name: string, rule: Simple, value: Scalar | undefined, change: (v: Scalar) => void)}
	<label class="grid gap-1 text-sm">
		{label(name)}
		{#if rule.type === 'boolean'}
			<input type="checkbox" checked={value === true} onchange={(e) => { change(e.currentTarget.checked); plan = null; }} />
		{:else if rule.type === 'integer'}
			<input class="rounded border p-2" type="number" step="1" value={Number(value ?? 0)}
				oninput={(e) => { change(e.currentTarget.valueAsNumber); plan = null; }} />
		{:else}
			<textarea class="rounded border p-2" rows="2" value={String(value ?? '')}
				oninput={(e) => { change(e.currentTarget.value); plan = null; }}></textarea>
		{/if}
	</label>
{/snippet}

<section class="space-y-4 rounded-xl border border-[var(--color-line)] p-5">
	<fieldset disabled={busy} class="grid gap-4">
		{#if blueprint.notebookProvider}
			<ProcedureTemplate blueprint={blueprint.id} load={input => {values = input; imports++; plan = null;}} />
		{/if}
		{#if blueprint.notebookProvider && !workspace}
			<label class="grid gap-1 text-sm">Notebook workspace
				<select aria-label="Notebook workspace" class="rounded border p-2" bind:value={target} onchange={() => {plan = null;}}>
					<option value="">{edit ? 'Use saved workspace' : 'Choose a Server'}</option>
					{#each targets as server}<option value={server.id}>{server.name} ({server.id})</option>{/each}
				</select>
			</label>
		{/if}
		{#each Object.entries(blueprint.inputSchema.properties) as [key, rule] (key)}
			{#if blueprint.notebookProvider && key === 'title'}
				<label class="grid gap-1 text-sm">Procedure title
					<input aria-label="Procedure title" class="rounded border p-2" value={String(values.title ?? '')}
						maxlength="200" oninput={e => {values.title = e.currentTarget.value; plan = null;}} />
				</label>
			{:else if blueprint.notebookProvider && key === 'input_name'}
				<label class="grid gap-1 text-sm">Promoted text input name
					<input class="rounded border p-2" value={String(values.input_name ?? 'text')} maxlength="64"
						oninput={e => {values.input_name = e.currentTarget.value; plan = null;}} />
				</label>
			{:else if blueprint.notebookProvider && key === 'steps'}
				{#key target + imports}
					<ProcedureSteps {blueprint} workspace={target} steps={rows(key)} change={next => {values[key] = next; plan = null;}}/>
				{/key}
			{:else if key === 'nodes' && rule.type === 'array' && blueprint.workflowSteps}
				<WorkflowGraph {field} acceptsConfig={rule.items.properties.config?.type === 'object'}
					requiresConfig={rule.items.required?.includes('config') ?? false} nodes={rows(key)} steps={blueprint.workflowSteps} change={next => { values[key] = next; plan = null; }} />
			{:else if rule.type === 'array'}
				<fieldset class="grid gap-3">
					<legend class="font-semibold">{label(key)}</legend>
					{#each rows(key) as row, i (row)}
						<div class="grid gap-2 rounded-lg border border-[var(--color-line)] p-3">
							{#each Object.entries(rule.items.properties) as [name, prop] (name)}
								{#if prop.type !== 'object'}
									{@render field(name, prop, row[name] as Scalar, v => { row[name] = v; })}
								{/if}
							{/each}
							<button onclick={() => { values[key] = rows(key).filter((_, n) => n !== i); plan = null; }}>Remove item</button>
						</div>
					{/each}
					<button class="justify-self-start rounded border px-3 py-1" onclick={() => addRow(key, rule.items.properties)}>Add item</button>
				</fieldset>
			{:else}
				{@render field(key, rule, values[key] as Scalar, v => { values[key] = v; })}
			{/if}
		{/each}
		<button class="justify-self-start rounded border px-3 py-1" disabled={Boolean(blueprint.notebookProvider && !edit?.restore && ((!target && !edit) || !rows('steps').length))} onclick={review}>{edit?.restore ? 'Preview rollback' : 'Preview'}</button>
	</fieldset>
	{#if plan}
		<h2 class="font-semibold">{plan.title}</h2>
		{#if plan.input}
			<details><summary>Saved definition</summary><pre class="overflow-auto whitespace-pre-wrap">{JSON.stringify(plan.input, null, 2)}</pre></details>
		{/if}
		{#if plan.version}<p>Version {plan.version}</p>{/if}
		{#if plan.pins}
			{#each Object.entries(plan.pins) as [pkg, pin] (pkg)}
				<p class="break-all text-sm">{pkg} · {pin.digest} · Grants {pin.grants.join(', ')}</p>
			{/each}
		{/if}
		{#if plan.template}
			<label class="grid gap-1 text-sm">Shareable procedure template
				<textarea readonly aria-label="Shareable procedure template" class="rounded border p-2 font-mono"
					value={JSON.stringify(plan.template, null, 2)}></textarea>
			</label>
		{/if}
		{#if plan.procedure}
			<dl class="grid gap-2 text-sm">
				<div><dt>Notebook workspace</dt><dd>{plan.procedure.workspace.name} ({plan.procedure.workspace.id}) · {plan.procedure.workspace.provider}</dd></div>
				<div><dt>Promoted inputs</dt><dd>{Object.entries(plan.procedure.inputs).map(([name, kind]) => name + ' (' + kind + ')').join(', ')}</dd></div>
				<div><dt>Protected review</dt><dd>{plan.procedure.output.source} → {plan.procedure.output.field} · {plan.procedure.view}</dd></div>
				<div><dt>Required grants</dt><dd>{plan.procedure.grants.join(', ')}</dd></div>
			</dl>
		{/if}
		{#if plan.detached}
			<p class="text-sm font-medium">Detached execution · {plan.detached.runner}</p>
			<code class="block break-all text-sm">{[plan.detached.command, ...(plan.detached.args ?? [])].join(' ')}</code>
			{#if plan.detached.required_env.length}
				<p class="text-sm">Required before Start: {plan.detached.required_env.join(', ')}</p>
			{/if}
		{:else if plan.execution === 'plugin-backed'}
			<p class="text-sm font-medium">Plugin-backed execution · {blueprint.id}</p>
		{/if}
		{#if plan.workspace}
			<dl class="grid gap-2 text-sm sm:grid-cols-2">
				<div><dt class="font-medium">Target</dt><dd>{plan.workspace.target.label} ({plan.workspace.target.id})</dd></div>
				<div><dt class="font-medium">Revision</dt><dd>{plan.workspace.target.revision}</dd></div>
				<div><dt class="font-medium">Execution location</dt><dd>{plan.workspace.execution.location}</dd></div>
				<div><dt class="font-medium">Native execution target</dt><dd>{plan.workspace.execution.native_target}</dd></div>
			</dl>
		{/if}
		{#each [['Tools', plan.tools], ['Resources', plan.resources], ['Prompts', plan.prompts]] as [heading, items]}
			{#if Array.isArray(items) && items.length}
				<h3 class="text-sm font-medium">{heading}</h3>
				<ul>{#each items as item}<li class="break-all font-mono text-sm">{item}</li>{/each}</ul>
			{/if}
		{/each}
		<PublicationSkills skills={plan.skills ?? []} />
		{#if plan.workflow}
			<h3 class="text-sm font-medium">Reviewed workflow</h3>
			<ol aria-label="Reviewed workflow" class="grid gap-2">
				{#each plan.workflow as node}
					<li>
						<strong>{node.source || 'Input'} → {node.id}</strong>
						<code>{node.step}</code> ({node.input} → {node.output})
						{#if node.config}<code>{JSON.stringify(node.config)}</code>{/if}
						{#if node.prefix} · Prefix <code>{JSON.stringify(node.prefix)}</code>{/if}
					</li>
				{/each}
			</ol>
		{/if}
		{#if plan.preview_id}
			{#if edit}
				{#key plan.preview_id}
					<BlueprintRehearsal blueprint={blueprint.id} serverId={edit.server_id} previewId={plan.preview_id} />
				{/key}
			{/if}
			<button class="rounded border px-3 py-2" disabled={busy} onclick={create}>{edit?.restore ? 'Restore revision' : edit ? 'Publish changes' : 'Create Server'}</button>
		{/if}
	{/if}
	{#if error}<p role="alert">{error}</p>{/if}
</section>
