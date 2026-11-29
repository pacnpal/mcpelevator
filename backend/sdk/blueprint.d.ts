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

/** The host supplies a directory scoped to the blueprint, Server and ownership generation. */
export interface InspectCell {
  workspace: string;
  target: { document: string; execution_target: string; cell: string };
}

export type CellInspection =
  | { status: 'unavailable' }
  | { before: string; precondition: 'atomic' | 'unsupported'; expected_revision?: string | null };

export interface ApplyCell extends InspectCell {
  operation_id: string;
  before: string;
  replacement: string;
  precondition: 'atomic';
  expected_revision: string;
}

export type CellEditResult =
  | { status: 'conflict' }
  | { status: 'applied'; revision?: string; undo_receipt?: string };
