export type RunSummary = {
  run_id: string;
  task: string;
  status: string;
  state_version: number;
  stop_reason?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
};

export type Evidence = {
  evidence_id: string;
  kind: string;
  tool_call_id: string;
  workspace_revision: string;
  path?: string | null;
  content_hash?: string | null;
  summary?: string | null;
  artifact_id?: string | null;
  ok: boolean;
};

export type Approval = {
  operation_id: string;
  digest: string;
  tool_name: string;
  arguments: unknown;
  workspace_revision: string;
  status: string;
  reason?: string | null;
  actor: string;
};

export type RunState = {
  run_id: string;
  task: string;
  status: string;
  state_version: number;
  step: number;
  current_plan?: string | null;
  plan_history: string[];
  steps: Array<Record<string, unknown>>;
  evidence: Evidence[];
  budget_usage: { steps_used: number; tool_calls_used: number };
  config: {
    budget: Budget;
    workspace_root: string;
  };
  approvals: Record<string, Approval>;
  effects: Record<string, Record<string, unknown>>;
  pending_operation?: Record<string, unknown> | null;
  workspace_revision: string;
  checkpoint_id?: string | null;
  stop_reason?: string | null;
  final_answer?: unknown;
  last_validation?: { ok?: boolean; checks?: Array<Record<string, unknown>> } | null;
  contract: {
    kind: string;
    acceptance_profiles?: string[];
    required_evidence_paths?: string[];
  };
};

export type Budget = {
  max_steps: number;
  max_tool_calls: number;
  command_timeout_seconds: number;
  max_output_bytes: number;
};

export type AuditItem = {
  seq: number;
  run_id: string;
  event: string;
  timestamp: string;
  state_version: number;
  tool_call_id?: string | null;
  actor: string;
  rule?: string | null;
  decision?: string | null;
  code?: string | null;
  workspace_revision?: string | null;
  duration_ms?: number | null;
  payload: Record<string, unknown>;
  previous_hash: string;
  event_hash: string;
};

export type CommandAction = "approve" | "reject" | "cancel" | "resume" | "reconcile";

export const terminalStates = new Set(["COMPLETED", "FAILED", "STOPPED"]);
