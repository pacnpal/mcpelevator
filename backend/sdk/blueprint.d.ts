export interface WorkflowNode {
  id: string;
  source: string;
  step: string;
  prefix: string;
}

export interface WorkflowStepInput<Value extends string | number | boolean = string> {
  value: Value;
  prefix: string;
}

export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
  /** Requires the server.publish grant. Page and message keys match the preview lists. */
  publication?: {
    workflow?: WorkflowNode[];
    pages: Record<string, string>;
    messages: Record<string, string>;
  };
}

export type ReadService = (grant: 'server.name') => Promise<string>;
