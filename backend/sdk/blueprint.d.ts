export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
  /** Requires the server.publish grant. Page and message keys match the preview lists. */
  publication?: {
    pages: Record<string, string>;
    messages: Record<string, string>;
    /** Optional titles and citations for published page URIs. */
    artifacts?: Record<string, {
      title: string;
      citation: string;
      kind: 'source' | 'preview' | 'export';
    }>;
    /** The provider's selected object. Omit the revision when it cannot be observed. */
    workspace?: { id: string; label: string; revision?: string };
  };
}

export type ReadService = (grant: 'server.name') => Promise<string>;
