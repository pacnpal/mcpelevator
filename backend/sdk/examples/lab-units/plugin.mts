import type { WorkflowStepInput } from '@mcpelevator/recipe';

function invoke(step: string, input: WorkflowStepInput): string {
  return input.value.trim() + ' ms';
}
