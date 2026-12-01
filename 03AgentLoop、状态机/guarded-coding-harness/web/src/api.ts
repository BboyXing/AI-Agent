import type { AuditItem, CommandAction, RunState, RunSummary } from "./types";

type CreateRunPayload = {
  task: string;
  contract: {
    kind: "understand" | "repair";
    test_profiles?: Record<string, string[]>;
    acceptance_profiles?: string[];
    required_evidence_paths?: string[];
    require_workspace_change?: boolean;
  };
};

async function jsonRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${response.status}: ${body || response.statusText}`);
  }
  return (await response.json()) as T;
}

export function listRuns(): Promise<RunSummary[]> {
  return jsonRequest("/api/runs");
}

export function getRun(runId: string): Promise<RunState> {
  return jsonRequest(`/api/runs/${encodeURIComponent(runId)}`);
}

export function deleteRun(runId: string): Promise<{ run_id: string; status: string }> {
  return jsonRequest(`/api/runs/${encodeURIComponent(runId)}`, {
    method: "DELETE",
  });
}

export function getAudit(runId: string, afterSeq = 0): Promise<AuditItem[]> {
  return jsonRequest(`/api/runs/${encodeURIComponent(runId)}/audit?after_seq=${afterSeq}`);
}

export function createRun(payload: CreateRunPayload): Promise<{ run_id: string; status: string }> {
  return jsonRequest("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function sendCommand(
  run: RunState,
  action: CommandAction,
  options: { operationId?: string; reason?: string; resolution?: "accept_current_workspace" | "abort" } = {},
): Promise<void> {
  const idempotencyKey =
    typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  await jsonRequest(`/api/runs/${encodeURIComponent(run.run_id)}/commands`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": idempotencyKey,
    },
    body: JSON.stringify({
      action,
      expected_state_version: run.state_version,
      operation_id: options.operationId,
      reason: options.reason,
      resolution: options.resolution,
    }),
  });
}

export function subscribeToAudit(
  runId: string,
  lastSeq: number,
  onEvent: (item: AuditItem) => void,
  onError: () => void,
): () => void {
  const source = new EventSource(
    `/api/runs/${encodeURIComponent(runId)}/events?after_seq=${lastSeq}`,
  );
  const handle = (event: MessageEvent<string>) => {
    try {
      onEvent(JSON.parse(event.data) as AuditItem);
    } catch {
      onError();
    }
  };
  const eventNames = [
    "run.started",
    "run.resumed",
    "run.completed",
    "run.failed",
    "run.stopped",
    "run.interrupted",
    "run.unknown_result",
    "run.workspace_changed",
    "run.reconciled",
    "state.changed",
    "plan.updated",
    "gate.rejected",
    "gate.decided",
    "approval.required",
    "approval.approved",
    "approval.rejected",
    "approval.invalidated",
    "tool.executing",
    "tool.completed",
    "tool.failed",
    "validation.completed",
    "validation.rejected",
    "workspace.changed",
    "audit.appended",
  ];
  for (const name of eventNames) source.addEventListener(name, handle as EventListener);
  source.onerror = onError;
  return () => source.close();
}

export function artifactUrl(runId: string, artifactId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}`;
}
