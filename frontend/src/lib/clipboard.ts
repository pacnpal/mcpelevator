export async function writeClipboard(
	text: string,
	fallback: HTMLElement | (() => HTMLElement | null) = document.body
): Promise<boolean> {
	try {
		if (navigator.clipboard?.writeText) {
			await navigator.clipboard.writeText(text);
			return true;
		}
	} catch {
		// fall through to the legacy path (non-secure contexts)
	}
	try {
		const container = typeof fallback === 'function' ? fallback() : fallback;
		if (!container) return false;
		const focused = document.activeElement;
		const ta = document.createElement('textarea');
		ta.value = text;
		ta.style.position = 'fixed';
		ta.style.opacity = '0';
		container.appendChild(ta);
		try {
			ta.select();
			return document.execCommand('copy');
		} finally {
			ta.remove(); // always unmount, even if copy throws
			if (focused instanceof HTMLElement && focused.isConnected && document.activeElement !== focused) {
				focused.focus({ preventScroll: true });
			}
		}
	} catch {
		return false;
	}
}
