import type { PreviewPlan } from '@mcpelevator/recipe';

function preview(input: { title: string }): PreviewPlan {
  return { title: input.title, tools: [], resources: [], prompts: [] };
}
