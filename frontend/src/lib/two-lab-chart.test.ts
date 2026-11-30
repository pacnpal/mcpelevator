import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';

it('shows the units question in the App and renders the answered comparison', () => {
	const frame = document.createElement('iframe');
	document.body.append(frame);
	try {
		const app = frame.contentWindow!;
		const page = frame.contentDocument!;
		Object.assign(app, { ResizeObserver: window.ResizeObserver });
		const chartHtml = readFileSync('../backend/app/plugins/two_lab_chart.html', 'utf8');
		page.open();
		page.write(chartHtml.replace('__PUBLISHER__', 'North'));
		page.close();

		const errors: string[] = [];
		app.addEventListener('error', (event) => {
			event.preventDefault();
			errors.push(event.message);
		});

		const finding = page.querySelector('#finding')!;
		const chart = page.querySelector<HTMLElement>('#chart')!;
		const notebook = { lab: 'North', notebook: 'research.ipynb', cells: ['north-a', 'north-b'] };
		const sendResult = (structuredContent: object) => app.dispatchEvent(new MessageEvent('message', {
			source: app.parent,
			data: { jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: { structuredContent } }
		}));
		const completed = { ...notebook, revision: 'notebook-revision', units: 'ms', runs: [450, 200], delta: 250 };

		sendResult(completed);
		expect(finding.textContent, errors.join('\n')).toBe('North research.ipynb: north-a − north-b = 250 ms');
		sendResult({ ...notebook, required: 'units', choices: ['ms', 's'] });
		expect(finding.textContent).toBe('North research.ipynb: choose units (ms or s).');
		expect(chart.hidden).toBe(true);
		sendResult(completed);
		expect(finding.textContent).toBe('North research.ipynb: north-a − north-b = 250 ms');
		expect(chart.hidden).toBe(false);
		expect(errors).toEqual([]);
	} finally {
		frame.remove();
	}
});
