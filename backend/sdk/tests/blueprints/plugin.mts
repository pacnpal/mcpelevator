import type { PreviewPlan } from '@mcpelevator/recipe';

function preview(inputs: { title: string }): PreviewPlan {
  return {title: inputs.title.toUpperCase(), tools: ['search'], resources: [], prompts: []};
}
