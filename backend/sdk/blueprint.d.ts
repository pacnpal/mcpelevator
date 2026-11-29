export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
}

export type ReadService = (grant: 'server.name') => Promise<string>;
