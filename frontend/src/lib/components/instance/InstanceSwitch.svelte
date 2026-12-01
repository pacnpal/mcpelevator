<script lang="ts">
	let { label, detail, checked, onchange, disabled = false }: {
		label: string; detail: string; checked: boolean; onchange: (value: boolean) => void; disabled?: boolean
	} = $props();
	const id = $props.id();
</script>
<div class="flex items-start justify-between gap-5">
	<div><label for={id} class="text-sm font-semibold text-ink">{label}</label>
		<p id={id + '-detail'} class="mt-1 max-w-prose text-sm text-ink-muted">{detail}</p>
	</div>
	<button {id} type="button" role="switch" aria-checked={checked} aria-label={label} aria-describedby={id + '-detail'}
		{disabled} onclick={() => onchange(!checked)}
		class="relative mt-1 inline-flex h-5 w-9 shrink-0 items-center rounded-full transition before:absolute before:-inset-2 disabled:opacity-50 {checked ? 'bg-accent' : 'bg-line-strong'}">
		<span class="switch-thumb inline-block size-4 rounded-full transition {checked ? 'translate-x-[18px]' : 'translate-x-0.5'}"></span>
	</button>
</div>
