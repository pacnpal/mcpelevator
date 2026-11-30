import type { ReadService, WorkflowNode } from '@mcpelevator/recipe';

function preview(input: { title: string; nodes: WorkflowNode[] }, read: ReadService) {
  const nodes = input.nodes.length ? input.nodes :
    read.implementations('org.editors/headline@1', 'caption').slice(0, 1)
      .map(step => ({id: 'caption', step, source: '', prefix: ''}));
  return {title: input.title, tools: ['run_workflow'], resources: [], prompts: [],
    publication: {pages: {}, messages: {}, workflow: nodes}};
}
