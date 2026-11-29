<script lang="ts">
	import { onMount } from 'svelte';
	import { errorMessage, getAuthStatus, listGroups } from '#lib/api.js';
	import type { GroupInfo } from '#lib/types.js';

	let { group, revision, disabled, onchange }: {
		group: GroupInfo | null;
		revision: string;
		disabled: boolean;
		onchange: (group: GroupInfo | null, revision: string) => void;
	} = $props();
	let groups = $state<GroupInfo[]>([]);
	let error = $state('');
	function selectGroup(name: string) {
		onchange(groups.find(item => item.name === name) ?? null, revision);
	}
	onMount(async () => {
		try {
			const auth = await getAuthStatus();
			if (auth.user?.role === 'admin') groups = await listGroups();
		} catch (err) {
			error = errorMessage(err);
		}
	});
</script>

{#if groups.length}
	<div class="flex flex-wrap items-center gap-3 text-sm">
		<label>Route
			<select aria-label="Connection route" value={group?.name ?? ''} {disabled}
				onchange={e => selectGroup(e.currentTarget.value)}>
				<option value="">Direct endpoint</option>
				{#each groups as item (item.name)}
					<option value={item.name}>Group · {item.name}</option>
				{/each}
			</select>
		</label>
		{#if group}
			<label>MCP revision
				<select aria-label="MCP revision" value={revision} {disabled}
					onchange={e => onchange(group, e.currentTarget.value)}>
					<option>2026-07-28</option>
					<option>2025-11-25</option>
				</select>
			</label>
		{/if}
	</div>
{:else if error}
	<p class="text-xs" role="status">Could not load group routes. {error}</p>
{/if}
