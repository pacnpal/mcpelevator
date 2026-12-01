<script lang="ts">
	let { loggedIn, logout }: { loggedIn: boolean; logout: () => void } = $props();
	let menu: HTMLDetailsElement;
	let trigger: HTMLElement;
	let chooser: HTMLSelectElement;

	export function openTheme() {
		menu.open = true;
		chooser.focus();
	}

	let theme = $state(document.documentElement.dataset.theme || 'system');

	function chooseTheme(choice: string) {
		theme = choice;
		if (choice === 'system') delete document.documentElement.dataset.theme;
		else document.documentElement.dataset.theme = choice;
		try {
			if (choice === 'system') localStorage.removeItem('mcpe-theme');
			else localStorage.setItem('mcpe-theme', choice);
		} catch {
			// The choice still applies to this document when storage is blocked.
		}
	}
</script>

<svelte:window
	onpointerdown={(event) => {
		if (menu.open && !menu.contains(event.target as Node)) menu.open = false;
	}}
	onkeydown={(event) => {
		if (event.key === 'Escape' && menu.open) {
			menu.open = false;
			trigger.focus();
		}
	}}
/>

<details bind:this={menu} class="relative">
	<summary
		bind:this={trigger}
		aria-label="User menu"
		title="User menu"
		class="nav-item top-bar-control size-9 cursor-pointer list-none"
	>
		<svg class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
			<circle cx="12" cy="8" r="3.5" />
			<path d="M4 21v-2a8 8 0 0 1 16 0v2" />
		</svg>
	</summary>
	<div class="absolute right-0 mt-2 w-40 rounded-card border border-line bg-surface p-3 text-sm text-ink">
		<label class="grid gap-1.5">
			Theme
			<select bind:this={chooser}
				value={theme}
				aria-label="Theme"
				class="rounded-lg border border-line-strong bg-surface-2 px-2 py-1.5"
				onchange={(event) => chooseTheme(event.currentTarget.value)}
			>
				<option value="system">System</option>
				<option value="light">Light</option>
				<option value="dark">Dark</option>
			</select>
		</label>
		{#if loggedIn}
			<button type="button" class="mt-2 w-full rounded-lg border border-line py-1.5" onclick={logout}>Log out</button>
		{/if}
	</div>
</details>
