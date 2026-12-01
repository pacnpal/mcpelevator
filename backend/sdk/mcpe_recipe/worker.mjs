// Appended to the author's module by the SDK.
import { createInterface as workerLines } from 'node:readline';

const messages = workerLines({ input: process.stdin })[Symbol.asyncIterator]();
function writeFrame(fields) {
  process.stdout.write(JSON.stringify({jsonrpc: '2.0', ...fields}) + '\n');
}
for (;;) {
  const { value, done } = await messages.next();
  if (done) break;
  const { id, method, params } = JSON.parse(value);
  if (method === 'shutdown' || method === 'cancel') break;
  if (method === 'initialize' && params.versions.includes('blueprint/1')) {
    const result = {version: 'blueprint/1'};
    const supported = ['workflow.config@1'];
    if (typeof reconcile === 'function') supported.push('exposure.controller@1', 'exposure.continuation@1');
    const selected = (params.features ?? []).filter(f => supported.includes(f));
    if (selected.length) result.features = selected;
    writeFrame({id, result});
  } else if (method === 'exposure.reconcile@1') {
    writeFrame({id, result: await reconcile(params)});
  } else if (method === 'lookupChange') {
    writeFrame({id, result: typeof lookupChange === 'function' ? await lookupChange(params) : null});
  } else if (method === 'applyChange') {
    writeFrame({id, result: await applyChange(params)});
  } else if (method === 'previewChange') {
    writeFrame({id, result: await previewChange(params)});
  } else if (method === 'workflow.invoke') {
    const result = params.config === undefined
      ? await invoke(params.step, params.input)
      : await invoke(params.step, params.input, params.config);
    writeFrame({id, result});
  } else if (method === 'dispatch') {
    const read = async service => {
      writeFrame({id: 'service', method: 'service.read', params: {handle: params.handles[service]}});
      return JSON.parse((await messages.next()).value).result;
    };
    const available = new Set(params.availableSteps ?? []);
    read.hasStep = step => available.has(step);
    read.implementations = (contract, method) => (params.implementations ?? [])
      .filter(step => step.contract === contract && step.method === method)
      .map(step => step.id);
    const result = await preview(params.input, read);
    if (result && Object.keys(result).length === 1 && typeof result.invalidField === 'string') {
      writeFrame({id, error: {code: -32602, message: 'Invalid input', data: {field: result.invalidField}}});
    } else writeFrame({id, result});
  } else break;
}
