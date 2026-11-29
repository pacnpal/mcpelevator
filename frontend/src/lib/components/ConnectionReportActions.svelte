<script lang="ts">
	import { clientCheckCommand } from '#lib/client-check.js';
	import type { ConnectionReport } from '#lib/diagnostics.js';

	let { report, endpoint }: { report: ConnectionReport; endpoint: string | null } = $props();
	const command = $derived(endpoint ? clientCheckCommand(endpoint, report.route) : null);
	let copied = $state(false);
	let showCommand = $state(false);

	async function copyCheck() {
		if (!command) return;
		try {
			await navigator.clipboard.writeText(command);
			copied = true;
		} catch {
			showCommand = true;
		}
	}

	function downloadReport() {
		// The gateway supplies sanitized stage text. Project only its evidence fields
		// so additions to the API response aren't implicitly included in the download.
		const observation = report.readiness?.observation;
		const evidence = {
			route: report.route,
			checked_at: report.checked_at,
			probe_location: report.probe_location,
			caller_role: report.caller_role,
			route_credential: report.route_credential,
			client_credential: 'untested',
			configuration_fingerprint: report.configuration_fingerprint,
			generation: report.generation,
			protocol_revision: report.protocol_revision,
			readiness: report.readiness && {
				build: report.readiness.build,
				account: report.readiness.account,
				observation: observation && {
					observed_at: observation.observed_at,
					machine_ref: observation.machine_ref,
					profile_ref: observation.profile_ref
				}
			},
			stages: report.stages.map(({ stage, status, reason, evidence, remedy, elapsed_ms }) => ({
				stage, status, reason, evidence, remedy, elapsed_ms
			}))
		};
		const blob = new Blob([JSON.stringify(evidence, null, 2) + '\n'], { type: 'application/json' });
		const url = URL.createObjectURL(blob);
		const anchor = document.createElement('a');
		anchor.href = url;
		anchor.download = 'mcp-connection-report.json';
		anchor.click();
		URL.revokeObjectURL(url);
	}
</script>

<p class="text-xs text-[var(--color-ink-muted)]">Client credential: untested.</p>
<div class="flex flex-wrap gap-2">
	<button type="button" class="rounded border border-[var(--color-line)] px-3 py-1.5 text-sm"
		onclick={downloadReport}>Download report</button>
	{#if command}
		<button type="button" class="rounded border border-[var(--color-line)] px-3 py-1.5 text-sm"
			onclick={copyCheck}>Copy client check</button>
	{/if}
</div>
{#if command}
	<p class="text-xs text-[var(--color-ink-muted)]">
		Run this anonymous curl check on your client device to see the HTTP status of a sessionless MCP discovery request.
		{#if report.route.startsWith('/s/')}
			Running it can wake an idle Server and run its Setup script.
		{/if}
	</p>
	{#if copied}<p role="status" class="text-xs">Client check copied.</p>{/if}
	{#if showCommand}
		<textarea aria-label="Client check command" class="w-full rounded border border-[var(--color-line)] p-2 font-mono text-xs"
			rows="5" readonly value={command}></textarea>
	{/if}
{/if}
