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
    writeFrame({id, result: {version: 'blueprint/1'}});
  } else if (method === 'lookupChange') {
    writeFrame({id, result: typeof lookupChange === 'function' ? await lookupChange(params) : null});
  } else if (method === 'applyChange') {
    writeFrame({id, result: await applyChange(params)});
  } else if (method === 'previewChange') {
    writeFrame({id, result: await previewChange(params)});
  } else if (method === 'workflow.invoke') {
    writeFrame({id, result: await invoke(params.step, params.input)});
  } else if (method === 'dispatch') {
    const read = async service => {
      writeFrame({id: 'service', method: 'service.read', params: {handle: params.handles[service]}});
      return JSON.parse((await messages.next()).value).result;
    };
    const available = new Set(params.availableSteps ?? []);
    read.hasStep = step => available.has(step);
    const result = await preview(params.input, read);
    if (result && Object.keys(result).length === 1 && typeof result.invalidField === 'string') {
      writeFrame({id, error: {code: -32602, message: 'Invalid input', data: {field: result.invalidField}}});
    } else writeFrame({id, result});
  } else break;
}
