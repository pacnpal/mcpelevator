<script lang="ts">
	import VerificationDetails from './VerificationDetails.svelte';
	import { verifyAccount, type AccountCheck, type AccountStatus, type ConnectionReport } from '#lib/diagnostics.js';

	let { serverId, report, onverified }: {
		serverId: string;
		report: ConnectionReport;
		onverified: (checked: ConnectionReport, result: AccountCheck) => void;
	} = $props();
	let verifying = $state(false);
	const labels: Record<AccountStatus, string> = {
		unchecked: 'Unchecked', verified: 'Verified', 'sign-in-required': 'Sign-in required',
		'vault-unavailable': 'Credential store unavailable', inconclusive: 'Inconclusive'
	};

	async function verify() {
		if (verifying) return;
		verifying = true;
		const checked = report;
		try {
			onverified(checked, await verifyAccount(serverId));
		} catch {
			onverified(checked, { account: 'inconclusive' });
		} finally {
			verifying = false;
		}
	}
	const discovery = $derived(report.stages.find(stage => stage.stage === 'discovery'));
</script>

<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
	<dt>Build readiness</dt><dd>{report.readiness?.build === 'built' ? 'Built' : 'Build required'}</dd>
	<dt>MCP reachability</dt><dd>{discovery?.status === 'pass' ? 'Discovery passed' : discovery?.evidence ?? 'Unchecked'}</dd>
	<dt>Account readiness</dt><dd aria-live="polite">{labels[report.readiness?.account ?? 'unchecked']}</dd>
</dl>
{#if report.readiness?.observation}
	<VerificationDetails observation={report.readiness.observation} />
{/if}

{#if report.can_verify_account}
	<button type="button" class="self-start rounded border border-[var(--color-line)] px-3 py-1.5 text-sm"
		disabled={verifying} onclick={verify}>{verifying ? 'Verifying…' : 'Verify account'}</button>
{/if}
