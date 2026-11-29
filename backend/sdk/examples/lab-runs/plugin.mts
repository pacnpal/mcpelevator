import type { WorkflowStepInput } from '@mcpelevator/recipe';

function invoke(step: string, { value }: WorkflowStepInput): string {
  const units = step === 'org.lab/compare-ms' ? 'ms' : 's';
  const input = JSON.parse(String(value));
  if (input.operation === 'describe') return JSON.stringify({ units });
  const cells: { source: string }[] = input.cells;
  const runs = cells.map(({ source }) => {
    const duration = /^Run [^:\r\n]+: ([0-9]+(?:\.[0-9]+)?) (ms|s)$/.exec(source.trim());
    if (!duration) throw new Error('Expected a run duration');
    const [, number, originalUnits] = duration;
    const seconds = Number(number) / (originalUnits === 'ms' ? 1000 : 1);
    return seconds * (units === 'ms' ? 1000 : 1);
  });
  const delta = Number((runs[0] - runs[1]).toFixed(9));
  return JSON.stringify({ units, runs, delta });
}
