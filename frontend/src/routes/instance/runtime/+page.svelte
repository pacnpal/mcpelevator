<script lang="ts">
	import { InstanceForm } from '#lib/components/instance/InstanceForm.svelte.js';
	import InstancePage from '#lib/components/instance/InstancePage.svelte';
	import InstanceSwitch from '#lib/components/instance/InstanceSwitch.svelte';

	function duration(text: string, label: string) {
		const value = Number(text);
		if (!Number.isSafeInteger(value) || value < 0) throw Error(label + ' must be a supported whole number.');
		return value;
	}

	const form = new InstanceForm(
		s => ({ docker_runner: s.docker_runner, control_mcp: s.control_mcp,
			idle_timeout_s: String(s.idle_timeout_s), usage_retention_days: String(s.usage_retention_days) }),
		d => ({ ...d, idle_timeout_s: duration(d.idle_timeout_s, 'Idle shutdown'), usage_retention_days: duration(d.usage_retention_days, 'Usage retention') })
	);
</script>
<InstancePage {form} warning={form.draft?.docker_runner && !form.settings?.docker_runner
	? "Enable the Docker runner? It grants root-equivalent access to the Docker host. Only continue if you trust every image." : ""} title="Runtime" description="Choose what servers may run, when they stop, and how long usage counts are kept.">
	{#if form.draft}
		<div id="docker-runner" class="p-5">
			<InstanceSwitch label="Enable the Docker runner" detail="Runs images on the mounted Docker daemon with root-equivalent access to its host. Enable only for trusted images."
				checked={form.draft.docker_runner} onchange={value => form.draft!.docker_runner = value} />
		</div>
		<div id="control-mcp" class="p-5">
			<InstanceSwitch label="Serve the control plane as an MCP server" detail="The built-in mcpelevator server lets agents manage this instance with the caller’s permissions."
				checked={form.draft.control_mcp} onchange={value => form.draft!.control_mcp = value} />
		</div>
		<div id="idle-shutdown" class="space-y-2 p-5">
			<label for="idle" class="block text-sm font-semibold">Idle shutdown</label>
			<p id="idle-help" class="text-sm text-ink-muted">Stop an idle server after this many seconds. Its next request wakes it. Use 0 to keep servers running.</p>
			<input id="idle" aria-label="Default idle shutdown in seconds" aria-describedby="idle-help" type="text" inputmode="numeric" pattern="[0-9]+" required
				bind:value={form.draft.idle_timeout_s} class="w-28 rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm tabular-nums" /> <span class="text-sm text-ink-muted">seconds</span>
		</div>
		<div id="usage-retention" class="space-y-2 p-5">
			<label for="retention" class="block text-sm font-semibold">Usage retention</label>
			<p id="retention-help" class="text-sm text-ink-muted">Keep per-server and per-tool call counts for this many days. Use 0 to keep them indefinitely.</p>
			<input id="retention" aria-label="Usage retention in days" aria-describedby="retention-help" type="text" inputmode="numeric" pattern="[0-9]+" required
				bind:value={form.draft.usage_retention_days} class="w-28 rounded-lg border border-line bg-surface-2 px-3 py-2 text-sm tabular-nums" /> <span class="text-sm text-ink-muted">days</span>
		</div>
	{/if}
</InstancePage>
{#if form.draft}<div class="mx-auto w-full max-w-4xl px-4 pb-6 sm:px-8"><a href="/settings?tab=plugins" class="text-sm text-accent underline">Manage plugins</a></div>{/if}
