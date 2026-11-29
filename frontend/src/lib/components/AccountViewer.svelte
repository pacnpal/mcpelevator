<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, request } from '#lib/api.js';

	type Status = { attempt?: string; state: string; remedy?: string; jpeg?: string };
	let { endpoint }: { endpoint: string } = $props();
	let attempt = $state('');
	let frame = $state('');
	let message = $state('');
	let busy = $state(true);
	let disconnected = $state(false);
	const controller = new AbortController();
	const signal = controller.signal;
	let inputQueue = Promise.resolve();
	let inputFailure: { attempt: string; error: ApiError } | undefined;

	function failed(error: unknown) {
		if (signal.aborted) return;
		message = error instanceof Error ? error.message : 'Connection interrupted.';
		frame = '';
		disconnected = true;
	}

	async function connect(start: boolean) {
		busy = true;
		inputFailure = undefined;
		try {
			const result = await request<Status>(endpoint, { method: start ? 'POST' : 'GET', cache: 'no-store', signal });
			disconnected = false;
			if (result.attempt && (start || ['opening', 'open'].includes(result.state))) {
				attempt = result.attempt;
				message = 'Opening private browser…';
			} else {
				attempt = '';
				message = result.state === 'idle' ? '' : result.remedy ?? result.state.replaceAll('-', ' ');
			}
		} catch (error) {
			failed(error);
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		void connect(false);
		return () => controller.abort();
	});

	$effect(() => {
		const id = attempt;
		if (!id || disconnected) return;
		let active = true;
		let retryingFrame = false;
		let timer: ReturnType<typeof setTimeout>;
		async function poll() {
			try {
				const result = await request<Status>(`${endpoint}/${id}/frame`, { cache: 'no-store', signal });
				if (!active) return;
				retryingFrame = false;
				if (result.state === 'opening' || result.state === 'open') {
					if (inputFailure?.attempt === id) {
						failed(inputFailure.error);
						return;
					}
					frame = result.jpeg ?? '';
					message = frame ? 'Click the browser, then type to sign in.' : 'Opening private browser…';
					timer = setTimeout(poll, 350);
				} else {
					attempt = '';
					frame = '';
					message = result.remedy ?? result.state.replaceAll('-', ' ');
				}
			} catch (error) {
				if (!active) return;
				// A capture can race the private display closing after sign-in.
				// Poll the same attempt once more for its final receipt.
				if (!retryingFrame && error instanceof ApiError && error.status === 503) {
					retryingFrame = true;
					frame = '';
					message = 'Waiting for private display…';
					timer = setTimeout(poll, 350);
				} else {
					failed(error);
				}
			}
		}
		void poll();
		return () => { active = false; clearTimeout(timer); };
	});

	async function cancel() {
		busy = true;
		try {
			await request(`${endpoint}/${attempt}`, { method: 'DELETE', signal });
			attempt = '';
			frame = '';
			message = 'Sign-in cancelled.';
		} catch (error) {
			failed(error);
		} finally {
			busy = false;
		}
	}

	function send(event: { click: [number, number] } | { key: string }) {
		const id = attempt;
		inputQueue = inputQueue.then(async () => {
			if (id !== attempt || disconnected || signal.aborted || inputFailure?.attempt === id) return;
			await request(`${endpoint}/${id}/input`, {
				method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(event), signal
			});
		}).catch(error => {
			if (id !== attempt || signal.aborted) return;
			if (error instanceof ApiError && (error.status === 409 || error.status === 503)) {
				// Closing the browser can interrupt input. Let the frame poll read
				// this attempt's receipt before showing an error. Never replay input.
				inputFailure = { attempt: id, error };
				return;
			}
			failed(error);
		});
	}

	function click(event: MouseEvent) {
		if (!event.detail) return;
		const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect();
		send({ click: [Math.floor(1024 * (event.clientX - bounds.left) / bounds.width),
			Math.floor(768 * (event.clientY - bounds.top) / bounds.height)] });
	}

	function key(event: KeyboardEvent) {
		if (event.key === 'Tab' && event.shiftKey) return; // Shift+Tab leaves the viewer.
		event.preventDefault();
		if (event.metaKey || event.ctrlKey || event.altKey) return;
		if ([...event.key].length === 1 || ['Enter', 'Backspace', 'Delete', 'Escape', 'Tab', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key))
			send({ key: event.key });
	}
</script>

<div class="grid gap-2">
	<button type="button" class="w-fit rounded border border-[var(--color-line)] px-3 py-1 text-sm"
		disabled={busy} onclick={() => disconnected ? connect(false) : attempt ? cancel() : connect(true)}>
		{disconnected ? 'Reconnect' : attempt ? 'Cancel sign-in' : 'Sign in here'}
	</button>
	{#if frame}
		<button type="button" aria-label="Interact with private browser" class="w-fit max-w-full"
			onclick={click} onkeydown={key} oncontextmenu={(e) => e.preventDefault()}>
			<img draggable="false" class="block h-auto max-w-full" width="1024" height="768"
				alt="Private sign-in browser" src={'data:image/jpeg;base64,' + frame} />
		</button>
	{/if}
	<span role="status" class="text-sm">{message}</span>
</div>
