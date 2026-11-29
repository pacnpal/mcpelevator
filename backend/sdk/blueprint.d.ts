export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
  /** Requires the server.publish grant. Page and message keys match the preview lists. */
  publication?: {
    pages: Record<string, string>;
    messages: Record<string, string>;
  };
}

export type ReadService = (grant: 'server.name') => Promise<string>;
