#!/usr/bin/env node
import { readFileSync } from 'node:fs';

const contract = JSON.parse(readFileSync(new URL('./mcpe_recipe/contract.json', import.meta.url), 'utf8'));
const fields = Object.keys(contract.properties).sort();

function validField(name, value) {
  const rule = contract.properties[name];
  if (typeof value !== 'string') return false;
  if ('const' in rule) return value === rule.const;
  return value.length <= rule.maxLength && value.match(new RegExp(rule.pattern))?.[0] === value;
}

function pack(path) {
  const recipe = JSON.parse(readFileSync(path, 'utf8'));
  if (!recipe || Object.keys(recipe).length !== fields.length) throw Error('Unexpected recipe fields');
  for (const name of fields) {
    if (!validField(name, recipe[name])) throw Error('Invalid ' + name);
  }
  if (recipe.urlField === recipe.credentialField) throw Error('Output field names must be distinct');
  const contribution = {
    credentialField: recipe.credentialField, id: recipe.name, point: recipe.kind, urlField: recipe.urlField
  };
  const manifest = {
    ...contract.bundle, id: recipe.namespace, version: recipe.version, contributes: [contribution]
  };
  return JSON.stringify(manifest, (key, value) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return value;
    return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
  });
}

function bindings(namespace, descriptor) {
  if (!validField('namespace', namespace)) throw Error('Invalid namespace');
  if (!/^[A-Z][A-Za-z0-9]*$/.test(descriptor.title)) throw Error('Invalid type name');
  const keys = Object.keys(descriptor.properties).sort();
  if (descriptor.type !== 'object' || JSON.stringify(keys) !== JSON.stringify([...descriptor.required].sort()))
    throw Error('Expected a descriptor with required string properties');
  const lines = ['export interface ' + descriptor.title + ' {'];
  for (const key of keys) {
    if (!/^[a-zA-Z][a-zA-Z0-9_]*$/.test(key)) throw Error('Invalid field name');
    const rule = descriptor.properties[key];
    if (typeof rule.const !== 'string' && rule.type !== 'string') throw Error('Unsupported property: ' + key);
    const literal = key === 'namespace' ? namespace : rule.const;
    lines.push('  ' + key + ': ' + (literal !== undefined ? JSON.stringify(literal) : 'string') + ';');
  }
  return [...lines, '}'].join('\n');
}

try {
  const [command, arg, flag, path] = process.argv.slice(2);
  if (command === 'bindings' && (!flag || flag === '--descriptor')) {
    console.log(bindings(arg, flag ? JSON.parse(readFileSync(path, 'utf8')) : contract));
  }
  else if (command === 'preview' && arg && flag) {
    const headers = {'Content-Type': 'application/json'};
    if (process.env.MCPE_PREVIEW_TOKEN) headers.Authorization = 'Bearer ' + process.env.MCPE_PREVIEW_TOKEN;
    const response = await fetch(arg, {
      method: 'POST', headers, body: readFileSync(flag), redirect: 'error', signal: AbortSignal.timeout(25000)
    });
    const result = await response.text();
    if (!response.ok) throw Error('Preview returned ' + response.status + ': ' + result.slice(0, 4096));
    console.log(result);
  }
  else if (command === 'pack-skills' && arg && flag) {
    const document = JSON.parse(readFileSync(arg, 'utf8'));
    if (document.contributes?.length !== 1 || document.contributes[0].point !== 'skill.pack@1')
      throw Error('Expected one skill.pack@1 contribution');
    document.contributes[0].instructions = new TextDecoder('utf-8', {fatal: true, ignoreBOM: true}).decode(readFileSync(flag));
    console.log(JSON.stringify(document));
  }
  else if (command === 'pack-blueprint' && arg && flag?.endsWith('.mts')) {
    const document = JSON.parse(readFileSync(arg, 'utf8'));
    const adapter = readFileSync(new URL('./worker.mjs', import.meta.url), 'utf8');
    document.worker = {runtime: 'typescript', source: readFileSync(flag, 'utf8') + '\n' + adapter};
    console.log(JSON.stringify(document));
  }
  else if (command === 'pack' && arg) console.log(pack(arg));
  else throw Error('Usage: mcpe-recipe pack FILE | bindings NAMESPACE');
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
