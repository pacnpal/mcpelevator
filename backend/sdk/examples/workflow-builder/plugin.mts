import type { PreviewPlan, WorkflowNode } from '@mcpelevator/recipe';

function preview(input: { title: string; nodes: WorkflowNode[] }): PreviewPlan {
  return {
    title: input.title,
    tools: ['run_workflow'],
    resources: [],
    prompts: [],
    publication: { pages: {}, messages: {}, workflow: input.nodes }
  };
}
