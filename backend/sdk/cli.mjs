#!/usr/bin/env node
import { compat } from './compat.mjs';
import { runFixture, scaffold } from './author.mjs';
import { readFileSync } from 'node:fs';
import { parseArgs } from 'node:util';

const contract = JSON.parse(readFileSync(new URL('./mcpe_recipe/contract.json', import.meta.url), 'utf8'));
const fields = Object.keys(contract.properties).sort();

function validField(name, value) {
  const rule = contract.properties[name];
  if (typeof value !== 'string') return false;
  if ('const' in rule) return value === rule.const;
  return value.length <= rule.maxLength && value.match(new RegExp(rule.pattern))?.[0] === value;
}

function readRecipe(path) {
  const recipe = JSON.parse(readFileSync(path, 'utf8'));
  if (!recipe || typeof recipe !== 'object' || Array.isArray(recipe)) throw Error('Recipe must be a JSON object');
  for (const key of contract.required) {
    if (!Object.hasOwn(recipe, key)) throw Error(key + ': required');
  }
  for (const key of Object.keys(recipe)) {
    if (!Object.hasOwn(contract.properties, key)) throw Error(key + ': unknown field');
  }
  for (const name of fields) {
    if (!validField(name, recipe[name])) throw Error('Invalid ' + name);
  }
  if (recipe.urlField === recipe.credentialField) throw Error('credentialField: must differ from urlField');
  return recipe;
}

function pack(path) {
  const recipe = readRecipe(path);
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

const scalars = new Map([['string', 'string'], ['integer', 'number'], ['boolean', 'boolean']]);

function bindings(namespace, descriptor, operation) {
  let result;
  if (operation) {
    const [id, method] = operation.split('#');
    const matches = (descriptor.contracts ?? [descriptor]).filter(d => d.contract === id);
    if (matches.length !== 1 || !Object.hasOwn(matches[0].methods, method))
      throw Error('Unknown contract operation');
    const selected = matches[0].methods[method];
    descriptor = selected.request;
    const fields = Object.values(descriptor.properties);
    const keys = Object.keys(descriptor).sort().join(',');
    if (keys !== 'additionalProperties,properties,required,title,type' || descriptor.additionalProperties !== false ||
        fields.length !== 1 || selected.errors?.length ||
        [...fields, selected.response].some(rule => Object.keys(rule).join() !== 'type' || !scalars.has(rule.type)))
      throw Error('Expected one closed scalar workflow input and a scalar response');
    result = scalars.get(selected.response.type);
  }
  if (!validField('namespace', namespace)) throw Error('Invalid namespace');
  if (!/^[A-Z][A-Za-z0-9]*$/.test(descriptor.title)) throw Error('Invalid type name');
  const keys = Object.keys(descriptor.properties).sort();
  if (descriptor.type !== 'object' || JSON.stringify(keys) !== JSON.stringify([...descriptor.required].sort()))
    throw Error('Expected a descriptor with required scalar properties');
  const lines = ['export interface ' + descriptor.title + ' {'];
  for (const key of keys) {
    if (!/^[a-zA-Z][a-zA-Z0-9_]*$/.test(key)) throw Error('Invalid field name');
    const rule = descriptor.properties[key];
    const scalar = scalars.get(rule.type);
    if ((rule.const !== undefined && typeof rule.const !== 'string') || (!scalar && rule.const === undefined))
      throw Error('Unsupported property: ' + key);
    const literal = key === 'namespace' && !operation ? namespace : rule.const;
    lines.push('  ' + key + ': ' + (literal !== undefined ? JSON.stringify(literal) : scalar) + ';');
  }
  lines.push('}');
  if (result) lines.push('export type ' + descriptor.title + 'Result = ' + result + ';');
  return lines.join('\n');
}

const usage = `Usage: mcpe-recipe COMMAND
  init [DIRECTORY] [--template recipe|blueprint]
  compat BASELINE CANDIDATE [--reverse] [--fixtures FILE]
  validate RECIPE.json
  bindings NAMESPACE [--descriptor FILE] [--operation CONTRACT#METHOD]
  pack RECIPE.json
  pack-blueprint MANIFEST.json PLUGIN.mts
  pack-skills MANIFEST.json GUIDE.md
  test BUNDLE.json FIXTURE.json
  preview URL PAYLOAD.json`;

try {
  const [command, arg, flag, path] = process.argv.slice(2);
  if (command === '--help' || command === '-h') console.log(usage);
  else if (command === 'compat') process.exitCode = compat(process.argv.slice(3));
  else if (command === 'init') {
    const {positionals, values} = parseArgs({
      args: process.argv.slice(3), allowPositionals: true,
      options: {template: {type: 'string', default: 'recipe'}}
    });
    if (positionals.length > 1 || !['recipe', 'blueprint'].includes(values.template))
      throw Error('Usage: mcpe-recipe init [DIRECTORY] [--template recipe|blueprint]');
    scaffold(positionals[0] ?? '.', values.template);
  }
  else if (command === 'test' && arg && flag && !path) {
    runFixture(arg, flag);
    console.log('Fixture passed');
  }
  else if (command === 'validate' && arg && !flag) {
    readRecipe(arg);
    console.log('Valid client recipe');
  }
  else if (command === 'bindings') {
    const {values, positionals} = parseArgs({
      args: process.argv.slice(3), allowPositionals: true,
      options: {descriptor: {type: 'string'}, operation: {type: 'string'}}
    });
    if (positionals.length !== 1) throw Error(usage);
    console.log(bindings(positionals[0], values.descriptor ? JSON.parse(readFileSync(values.descriptor, 'utf8')) : contract, values.operation));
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
    const continuation = document.contributes?.some(entry =>
      entry?.point === 'exposure.controller@1' && entry.continuationVersion === 1);
    const adapterFile = continuation ? 'worker_continuation_v1.mjs' : 'worker.mjs';
    const adapter = readFileSync(new URL('./mcpe_recipe/' + adapterFile, import.meta.url), 'utf8');
    document.worker = {runtime: 'typescript', source: readFileSync(flag, 'utf8') + '\n' + adapter};
    console.log(JSON.stringify(document));
  }
  else if (command === 'pack' && arg) console.log(pack(arg));
  else throw Error(usage);
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
