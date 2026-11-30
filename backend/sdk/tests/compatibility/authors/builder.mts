import type { ReadService, WorkflowNode } from '@mcpelevator/recipe';

function preview(input: {title: string; nodes: WorkflowNode[]}, read: ReadService) {
  const step = read.hasStep('org.words/upper') ? 'org.words/upper' : 'org.words/format';
  return {title: input.title, tools: ['run_workflow'], resources: [], prompts: [],
    publication: {pages: {}, messages: {}, workflow: input.nodes.map(node => ({...node, step}))}};
}
