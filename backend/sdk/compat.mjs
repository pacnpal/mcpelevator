// Offline descriptor inclusion and archived-fixture checks. The installed wheel
// and npm command exercise the same public compatibility cases.
import { openSync, readSync, closeSync } from 'node:fs';
import { isDeepStrictEqual as same, parseArgs } from 'node:util';

const types = new Set(['string', 'integer', 'boolean', 'null', 'object']);
const schemaKeys = new Set(['$id', '$schema', 'title', 'description', 'default', 'bundle', 'type', 'const',
  'pattern', 'maxLength', 'properties', 'required', 'additionalProperties']);
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const namePattern = /^[A-Za-z_][A-Za-z0-9_.-]{0,127}$/;
const finding = (status, field, action) => ({ status, field, action });
const review = (field, action) => finding('review', field, action);
const known = (obj, keys) => Object.keys(obj).every(key => keys.includes(key));

function readJson(path) {
  const fd = openSync(path, 'r');
  const buf = Buffer.alloc(1024 * 1024 + 1);
  let used = 0;
  try {
    while (used < buf.length) {
      const n = readSync(fd, buf, used, buf.length - used);
      if (!n) break;
      used += n;
    }
  } finally {
    closeSync(fd);
  }
  if (used === buf.length) throw Error();
  const raw = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(buf.subarray(0, used));
  return JSON.parse(raw, (_key, value, context) => {
    if (typeof value !== 'number') return value;
    if (!context?.source || !/^-?\d+$/.test(context.source)) throw Error();
    // Keep the original integer until its domain is checked, including values
    // beyond Number.MAX_SAFE_INTEGER that JSON.parse otherwise rounds.
    return Number.isSafeInteger(value) ? value : BigInt(context.source);
  });
}

function checkSchema(rule, path) {
  if (!object(rule) || Object.keys(rule).some(key => !schemaKeys.has(key)))
    return review(path, 'Resolve references and review unsupported schema keywords.');
  if (Object.hasOwn(rule, '$schema') && rule.$schema !== 'https://json-schema.org/draft/2020-12/schema')
    return review(path, 'Review the declared schema dialect.');
  if (!types.has(rule.type) && (Object.hasOwn(rule, 'type') || !Object.hasOwn(rule, 'const')))
    return review(path, 'Supply a supported type or constant.');
  if (Object.hasOwn(rule, 'maxLength') && (!Number.isSafeInteger(rule.maxLength) || rule.maxLength < 0)) throw Error();
  if (Object.hasOwn(rule, 'const') && rule.const !== null && !['string', 'boolean'].includes(typeof rule.const) &&
      !Number.isSafeInteger(rule.const)) return review(path, 'Review the portable representation of the constant.');
  if (Object.hasOwn(rule, 'pattern') && typeof rule.pattern !== 'string') throw Error();
  if (Object.hasOwn(rule, 'additionalProperties') && typeof rule.additionalProperties !== 'boolean')
    return review(path, 'Review the schema for additional properties.');
  const props = Object.hasOwn(rule, 'properties') ? rule.properties : {};
  const required = Object.hasOwn(rule, 'required') ? rule.required : [];
  if (!object(props) || !Array.isArray(required) || required.some(k => !Object.hasOwn(props, k)))
    return review(path, 'Review object declarations and required fields.');
  for (const [key, child] of Object.entries(props)) {
    if (!namePattern.test(key)) throw Error();
    const issue = checkSchema(child, path + '.' + key);
    if (issue) return issue;
  }
}

function shape(sender, receiver, path) {
  if (same(sender, receiver)) return [];
  if (types.has(sender.type) && types.has(receiver.type) && sender.type !== receiver.type)
    return [finding('incompatible', path, 'Keep the declared wire type or negotiate a new contract.')];
  if (sender.type !== 'object' || receiver.type !== 'object') return [review(path, 'Review the changed schema.')];
  const keys = ['type', 'required', 'properties', 'additionalProperties'];
  const extras = [...new Set([...Object.keys(sender), ...Object.keys(receiver)])].filter(k => !keys.includes(k));
  if (extras.includes('const') || extras.some(k => !Object.hasOwn(sender, k) || !Object.hasOwn(receiver, k) || !same(sender[k], receiver[k])))
    return [review(path, 'Review changes to object constraints or references.')];
  const required = (receiver.required ?? []).filter(key => !(sender.required ?? []).includes(key));
  if (required.length) return required.sort().map(key =>
    finding('incompatible', path + '.' + key, 'Allow omission or negotiate the new requirement.'));
  const src = sender.properties ?? {};
  const dst = receiver.properties ?? {};
  const results = [];
  for (const key of [...new Set([...Object.keys(src), ...Object.keys(dst)])].sort()) {
    const field = path + '.' + key;
    if (Object.hasOwn(src, key) && Object.hasOwn(dst, key)) results.push(...shape(src[key], dst[key], field));
    else if (Object.hasOwn(src, key) && receiver.additionalProperties === false)
      results.push(finding('incompatible', field, 'Omit this field or negotiate support before sending it.'));
    else if (Object.hasOwn(Object.hasOwn(src, key) ? src[key] : dst[key], 'default'))
      results.push(review(field, 'Review default behavior for omitted values.'));
    else if (Object.hasOwn(dst, key) && sender.additionalProperties !== false)
      results.push(review(field, 'Check previously unconstrained values for this field.'));
    else results.push(finding('compatible', field, "The receiver accepts the sender's existing shape."));
  }
  if (sender.additionalProperties !== false && receiver.additionalProperties === false)
    results.push(finding('incompatible', path, 'Continue accepting unknown fields or negotiate a closed shape.'));
  return results;
}

function descriptorIssue(doc) {
  if (!object(doc)) throw Error();
  if (!Object.hasOwn(doc, 'methods')) return checkSchema(doc, 'request');
  if (!known(doc, ['contract', 'methods']) || typeof doc.contract !== 'string' || !object(doc.methods) ||
      Object.keys(doc.methods).length === 0) throw Error();
  for (const [name, method] of Object.entries(doc.methods)) {
    if (!namePattern.test(name) || !object(method)) throw Error();
    if (!known(method, ['request', 'response', 'errors'])) return review(name, 'Review unrecognized method semantics.');
    if (('errors' in method && !Array.isArray(method.errors)) || !(method.errors ?? []).every(Number.isSafeInteger)) throw Error();
    for (const side of ['request', 'response']) {
      const issue = checkSchema(method[side], name + '.' + side);
      if (issue) return issue;
    }
  }
}

function compare(old, next) {
  const issue = descriptorIssue(old) || descriptorIssue(next);
  if (issue) return [issue];
  if (Object.hasOwn(old, 'methods') !== Object.hasOwn(next, 'methods')) throw Error();
  if (!old.methods) return shape(old, next, 'request');
  if (old.contract !== next.contract) return [review('contract', 'Verify that these descriptors identify the same contract.')];
  const results = [];
  for (const name of [...new Set([...Object.keys(old.methods), ...Object.keys(next.methods)])].sort()) {
    if (!Object.hasOwn(old.methods, name)) results.push(finding('compatible', name, 'Existing consumers may omit this method.'));
    else if (!Object.hasOwn(next.methods, name)) results.push(finding('incompatible', name, 'Keep the prior method or negotiate another contract.'));
    else {
      const consumer = old.methods[name], provider = next.methods[name];
      results.push(...shape(consumer.request, provider.request, name + '.request'),
        ...shape(provider.response, consumer.response, name + '.response'));
      if ((provider.errors ?? []).some(code => !(consumer.errors ?? []).includes(code)))
        results.push(finding('incompatible', name + '.errors', 'Negotiate new error codes before returning them.'));
    }
  }
  return results;
}

function fixtureIssue(value, rule, field) {
  if (!known(rule, ['type','properties','required','additionalProperties','const','maxLength','default','description','title']))
    return review(field, 'Review fixture constraints outside the supported subset.');
  if (Object.hasOwn(rule, 'const') && !same(rule.const, value)) return finding('incompatible', field, 'Use the declared constant.');
  if (typeof value === 'string' && [...value].length > rule.maxLength)
    return finding('incompatible', field, 'Keep the string within the declared length.');
  if (!rule.type && Object.hasOwn(rule, 'const')) return;
  if (rule.type === 'integer' && typeof value === 'bigint')
    return finding('incompatible', field, 'Use an integer in the portable JavaScript safe range.');
  const kind = value === null ? 'null' : Number.isSafeInteger(value) ? 'integer' : Array.isArray(value) ? 'array' : typeof value;
  if (kind !== rule.type) return finding('incompatible', field, 'Use the declared wire type.');
  if (kind !== 'object') return;
  for (const k of rule.required ?? []) {
    if (!Object.hasOwn(value, k)) return finding('incompatible', field + '.' + k, 'Supply the required field.');
  }
  for (const k of Object.keys(value)) {
    if (Object.hasOwn(rule.properties ?? {}, k)) {
      const issue = fixtureIssue(value[k], rule.properties[k], field + '.' + k);
      if (issue) return issue;
    } else if (rule.additionalProperties === false) return finding('incompatible', field, 'Omit the unknown field.');
  }
}

function replay(docs, samples, findings) {
  if (!Array.isArray(samples) || !samples.length) throw Error();
  let passed = 0;
  for (const sample of samples) {
    if (!object(sample) || !known(sample, ['method','request','response','error']) ||
        !['request','response','error'].some(k => Object.hasOwn(sample, k)) ||
        (Object.hasOwn(sample, 'response') && Object.hasOwn(sample, 'error'))) throw Error();
    const name = sample.method;
    if (typeof name !== 'string' || docs.every(doc => !Object.hasOwn(doc.methods, name))) throw Error();
    if (docs.some(doc => !Object.hasOwn(doc.methods, name))) {
      findings.push(finding('incompatible', name, 'Provide the archived operation before replaying its fixture.'));
      continue;
    }
    let issue;
    if (Object.hasOwn(sample, 'error')) {
      if (!Number.isSafeInteger(sample.error)) throw Error();
      if (docs.some(doc => !(doc.methods[name].errors ?? []).includes(sample.error)))
        issue = finding('incompatible', name + '.errors', 'Declare or negotiate the archived error code.');
    }
    for (const side of ['request','response']) {
      if (issue || !Object.hasOwn(sample, side)) continue;
      for (const doc of docs) {
        issue = fixtureIssue(sample[side], doc.methods[name][side], name + '.' + side);
        if (issue) break;
      }
    }
    if (issue) findings.push(issue);
    else passed++;
  }
  return passed;
}

export function compat(args) {
  let findings = [], fixturesPassed = 0;
  try {
    const { positionals, values: { fixtures, reverse, help } } = parseArgs({
      args, allowPositionals: true,
      options: { fixtures: { type: 'string' }, reverse: { type: 'boolean' }, help: { type: 'boolean', short: 'h' } }
    });
    if (help) {
      console.log('Usage: mcpe-recipe compat BASELINE CANDIDATE [--reverse] [--fixtures FILE]');
      return 0;
    }
    if (positionals.length !== 2) throw Error();
    const [baseline, candidate] = positionals;
    const docs = [readJson(baseline), readJson(candidate)];
    findings = reverse ? compare(docs[1], docs[0]) : compare(...docs);
    if (fixtures) fixturesPassed = replay(docs, readJson(fixtures), findings);
  } catch {
    findings.push(review('contract', 'Check the descriptors and archived fixture format.'));
  }
  const status = ['incompatible','review'].find(s => findings.some(f => f.status === s)) ?? 'compatible';
  console.log(JSON.stringify({ status, findings, fixturesPassed }));
  return { compatible: 0, incompatible: 1, review: 2 }[status];
}
