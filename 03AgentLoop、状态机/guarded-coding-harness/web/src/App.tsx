import { FormEvent, useEffect, useMemo, useState } from "react";

import {
  artifactUrl,
  createRun,
  deleteRun,
  getAudit,
  getRun,
  listRuns,
  sendCommand,
  subscribeToAudit,
} from "./api";
import {
  terminalStates,
  type AuditItem,
  type CommandAction,
  type RunState,
  type RunSummary,
} from "./types";

const stateOrder = [
  "READY",
  "RUNNING",
  "WAITING_APPROVAL",
  "VALIDATING",
  "COMPLETED",
];
const activeStatuses = new Set(["RUNNING", "WAITING_APPROVAL", "VALIDATING"]);

type SortMode = "updated_desc" | "updated_asc" | "status" | "task";
type ToolCallAudit = {
  toolCallId: string;
  toolName: string;
  events: AuditItem[];
  preChecks: Array<Record<string, unknown>>;
  postChecks: Array<Record<string, unknown>>;
  argumentsValue?: Record<string, unknown>;
  code: string;
  decision: string;
};

function sortRuns(rows: RunSummary[], mode: SortMode) {
  return [...rows].sort((left, right) => {
    if (mode === "status") {
      return left.status.localeCompare(right.status) || left.task.localeCompare(right.task);
    }
    if (mode === "task") {
      return left.task.localeCompare(right.task);
    }
    const leftTime = Date.parse(left.updated_at ?? left.created_at ?? "") || 0;
    const rightTime = Date.parse(right.updated_at ?? right.created_at ?? "") || 0;
    return mode === "updated_asc" ? leftTime - rightTime : rightTime - leftTime;
  });
}

function formatTime(value: string) {
  return new Date(value).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function shortHash(value?: string | null) {
  if (!value) return "—";
  return `${value.slice(0, 8)}…${value.slice(-4)}`;
}

function StatusRail({ status }: { status: string }) {
  const interrupted = !stateOrder.includes(status);
  return (
    <div className="state-rail" aria-label={`Agent status ${status}`}>
      {stateOrder.map((item) => {
        const activeIndex = stateOrder.indexOf(status);
        const itemIndex = stateOrder.indexOf(item);
        const state = activeIndex >= 0 && itemIndex <= activeIndex ? "past" : "";
        return (
          <div className={`state-node ${state} ${item === status ? "active" : ""}`} key={item}>
            <span />
            <small>{item.replaceAll("_", " ")}</small>
          </div>
        );
      })}
      {interrupted && <div className="state-node active danger">{status}</div>}
    </div>
  );
}

export default function App() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [run, setRun] = useState<RunState | null>(null);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [task, setTask] = useState("Fix the failing test and explain the change.");
  const [kind, setKind] = useState<"repair" | "understand">("repair");
  const [profileName, setProfileName] = useState("unit");
  const [profileCommand, setProfileCommand] = useState("python -m pytest -q");
  const [auditQuery, setAuditQuery] = useState("");
  const [sortMode, setSortMode] = useState<SortMode>("updated_desc");
  const [deleteCandidate, setDeleteCandidate] = useState<RunSummary | null>(null);

  const refreshRuns = async () => {
    try {
      const rows = await listRuns();
      setRuns(rows);
      setSelectedId((current) => current ?? sortRuns(rows, "updated_desc")[0]?.run_id ?? null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to load runs");
    }
  };

  const refreshRun = async (runId: string) => {
    try {
      const [nextRun, nextAudit] = await Promise.all([getRun(runId), getAudit(runId)]);
      setRun(nextRun);
      setAudit(nextAudit);
      setError(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to load run");
    }
  };

  useEffect(() => {
    void refreshRuns();
    const timer = window.setInterval(() => void refreshRuns(), 5000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    void refreshRun(selectedId);
  }, [selectedId]);

  useEffect(() => {
    if (!selectedId) return;
    const last = audit.at(-1)?.seq ?? 0;
    return subscribeToAudit(
      selectedId,
      last,
      (item) => {
        setAudit((current) =>
          current.some((entry) => entry.seq === item.seq)
            ? current
            : [...current, item].sort((a, b) => a.seq - b.seq),
        );
        void refreshRun(selectedId);
        if (item.event.startsWith("run.") || item.event.startsWith("approval.")) {
          void refreshRuns();
        }
      },
      () => setError("SSE disconnected; reconnecting automatically"),
    );
  }, [selectedId, audit.length === 0]);

  const pendingApproval = run?.pending_operation?.operation_id
    ? run.approvals[String(run.pending_operation.operation_id)]
    : undefined;

  const filteredAudit = useMemo(() => {
    const query = auditQuery.trim().toLowerCase();
    if (!query) return audit;
    return audit.filter((item) =>
      JSON.stringify(item).toLowerCase().includes(query),
    );
  }, [audit, auditQuery]);

  const orderedRuns = useMemo(() => sortRuns(runs, sortMode), [runs, sortMode]);

  const toolCallAudit = useMemo(() => {
    const approvalCalls = new Map<string, string>();
    for (const item of audit) {
      const operationId = item.payload.operation_id;
      if (typeof operationId === "string" && item.tool_call_id) {
        approvalCalls.set(operationId, item.tool_call_id);
      }
    }
    const grouped = new Map<string, AuditItem[]>();
    for (const item of audit) {
      const operationId = item.payload.operation_id;
      const toolCallId =
        item.tool_call_id ??
        (typeof operationId === "string" ? approvalCalls.get(operationId) : undefined);
      if (!toolCallId) continue;
      const events = grouped.get(toolCallId) ?? [];
      events.push(item);
      grouped.set(toolCallId, events);
    }
    return [...grouped.entries()]
      .map(([toolCallId, events]): ToolCallAudit => {
        const ordered = [...events].sort((left, right) => left.seq - right.seq);
        const preChecks: Array<Record<string, unknown>> = [];
        const postChecks: Array<Record<string, unknown>> = [];
        let toolName = "";
        let argumentsValue: Record<string, unknown> | undefined;
        for (const item of ordered) {
          const checks = item.payload.pre_checks;
          if (Array.isArray(checks)) {
            preChecks.push(...(checks as Array<Record<string, unknown>>));
          }
          const after = item.payload.post_checks;
          if (Array.isArray(after)) {
            postChecks.push(...(after as Array<Record<string, unknown>>));
          }
          if (typeof item.payload.tool_name === "string") {
            toolName = item.payload.tool_name;
          }
          const args = item.payload.arguments;
          if (args && typeof args === "object" && !Array.isArray(args)) {
            argumentsValue = args as Record<string, unknown>;
          }
        }
        if (!preChecks.length) {
          preChecks.push(
            ...ordered
              .filter((item) => !["tool.completed", "tool.failed"].includes(item.event))
              .map((item) => ({
                name: item.rule ?? item.event,
                ok: !["deny", "confirm"].includes(item.decision ?? ""),
                code: item.code ?? undefined,
              })),
          );
        }
        if (!postChecks.length) {
          postChecks.push(
            ...ordered
              .filter((item) => ["tool.completed", "tool.failed"].includes(item.event))
              .map((item) => ({
                name: item.event,
                ok: item.event === "tool.completed" && item.code === "OK",
                code: item.code ?? undefined,
              })),
          );
        }
        const finalEvent = ordered.at(-1);
        return {
          toolCallId,
          toolName: toolName || "unknown_tool",
          events: ordered,
          preChecks,
          postChecks,
          argumentsValue,
          code: finalEvent?.code ?? "UNKNOWN",
          decision: finalEvent?.decision ?? "unknown",
        };
      })
      .sort((left, right) => (left.events[0]?.seq ?? 0) - (right.events[0]?.seq ?? 0));
  }, [audit]);

  async function confirmDelete() {
    if (!deleteCandidate) return;
    try {
      await deleteRun(deleteCandidate.run_id);
      setRuns((current) => current.filter((item) => item.run_id !== deleteCandidate.run_id));
      if (selectedId === deleteCandidate.run_id) {
        setSelectedId(null);
        setRun(null);
        setAudit([]);
      }
      setDeleteCandidate(null);
      setError(null);
      await refreshRuns();
    } catch (reason) {
      setDeleteCandidate(null);
      setError(reason instanceof Error ? reason.message : "Unable to delete run");
    }
  }

  async function startRun(event: FormEvent) {
    event.preventDefault();
    try {
      const profileArgv = profileCommand.trim().split(/\s+/).filter(Boolean);
      if (kind === "repair" && (!profileName.trim() || !profileArgv.length)) {
        throw new Error("Repair runs need a profile name and command");
      }
      const created = await createRun({
        task,
        contract:
          kind === "repair"
            ? {
                kind,
                test_profiles: { [profileName.trim()]: profileArgv },
                acceptance_profiles: [profileName.trim()],
                require_workspace_change: true,
              }
            : { kind, required_evidence_paths: [] },
      });
      setSelectedId(created.run_id);
      setError(null);
      await refreshRuns();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to start run");
    }
  }

  async function command(
    action: CommandAction,
    options: { reason?: string; resolution?: "accept_current_workspace" | "abort" } = {},
  ) {
    if (!run) return;
    try {
      await sendCommand(run, action, {
        operationId: String(run.pending_operation?.operation_id ?? ""),
        ...options,
      });
      setError(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Command failed");
      if (reason instanceof Error && reason.message.startsWith("409")) {
        await refreshRun(run.run_id);
      }
    }
  }

  return (
    <div className="app-shell">
      <aside className="run-sidebar">
        <header className="brand">
          <div className="brand-mark">GH</div>
          <div>
            <p>GUARDED HARNESS</p>
            <span>Agent flight recorder</span>
          </div>
        </header>

        <form className="launch-form" onSubmit={startRun}>
          <label>
            New run
            <textarea value={task} onChange={(event) => setTask(event.target.value)} />
          </label>
          <div className="segmented" aria-label="Task type">
            <button type="button" className={kind === "repair" ? "selected" : ""} onClick={() => setKind("repair")}>
              Repair
            </button>
            <button
              type="button"
              className={kind === "understand" ? "selected" : ""}
              onClick={() => setKind("understand")}
            >
              Understand
            </button>
          </div>
          {kind === "repair" && (
            <div className="profile-fields">
              <label>
                Acceptance profile
                <input
                  aria-label="Acceptance profile"
                  value={profileName}
                  onChange={(event) => setProfileName(event.target.value)}
                />
              </label>
              <label>
                Command argv
                <input
                  aria-label="Acceptance command"
                  value={profileCommand}
                  onChange={(event) => setProfileCommand(event.target.value)}
                />
              </label>
            </div>
          )}
          <button className="primary" type="submit">
            Launch agent
          </button>
        </form>

        <div className="run-list-label">
          <span>Runs</span>
          <span>{runs.length.toString().padStart(2, "0")}</span>
        </div>
        <label className="run-sort">
          <span>Sort</span>
          <select
            aria-label="Sort runs"
            value={sortMode}
            onChange={(event) => setSortMode(event.target.value as SortMode)}
          >
            <option value="updated_desc">Recently updated</option>
            <option value="updated_asc">Oldest updated</option>
            <option value="status">Status</option>
            <option value="task">Task name</option>
          </select>
        </label>
        <nav className="run-list" aria-label="Runs">
          {orderedRuns.map((item, index) => (
            <article
              key={item.run_id}
              className={`run-row ${selectedId === item.run_id ? "selected" : ""}`}
            >
              <button
                type="button"
                className="run-select"
                onClick={() => setSelectedId(item.run_id)}
              >
                <span className="run-index">{String(index + 1).padStart(2, "0")}</span>
                <span className="run-copy">
                  <strong>{item.task}</strong>
                  <small>
                    {item.run_id} · {item.status} · v{item.state_version}
                  </small>
                </span>
              </button>
              <button
                type="button"
                className="run-delete"
                aria-label={`Delete ${item.run_id}`}
                title={
                  activeStatuses.has(item.status)
                    ? "Cancel or finish this run before deleting"
                    : "Archive this run"
                }
                disabled={activeStatuses.has(item.status)}
                onClick={() => setDeleteCandidate(item)}
              >
                Delete
              </button>
            </article>
          ))}
          {!runs.length && <p className="empty">No runs recorded yet.</p>}
        </nav>
      </aside>

      <main className="workspace">
        <div className="topbar">
          <div>
            <span className="eyebrow">LIVE OPERATIONS</span>
            <h1>{run?.task ?? "Select a run"}</h1>
          </div>
          <div className="live-pill">
            <i />
            {run ? run.status : "IDLE"}
          </div>
        </div>

        {error && (
          <div className="error-banner" role="alert">
            {error}
            <button type="button" onClick={() => setError(null)} aria-label="Dismiss">
              ×
            </button>
          </div>
        )}

        {!run ? (
          <section className="empty-stage">
            <span>01</span>
            <h2>Start or select a guarded run.</h2>
            <p>The state, approvals, evidence and audit trail will appear here in real time.</p>
          </section>
        ) : (
          <>
            <section className="status-band panel">
              <StatusRail status={run.status} />
              <div className="status-meta">
                <span>RUN {run.run_id}</span>
                <span>VERSION {run.state_version}</span>
                <span>STEP {run.step}</span>
                <span>STOP {run.stop_reason ?? "—"}</span>
              </div>
            </section>

            {pendingApproval && (
              <section className="approval-panel" aria-label="Approval required">
                <div>
                  <span className="eyebrow alert">ACTION REQUIRED</span>
                  <h2>{pendingApproval.tool_name}</h2>
                  <pre>{JSON.stringify(pendingApproval.arguments, null, 2)}</pre>
                  <small>Revision {shortHash(pendingApproval.workspace_revision)}</small>
                </div>
                <div className="approval-actions">
                  <button
                    className="primary"
                    type="button"
                    onClick={() => command("approve", { reason: "Approved in console" })}
                  >
                    Approve once
                  </button>
                  <button
                    className="danger-outline"
                    type="button"
                    onClick={() => command("reject", { reason: "Rejected in console" })}
                  >
                    Reject
                  </button>
                </div>
              </section>
            )}

            <div className="dashboard-grid">
              <section className="panel plan-panel">
                <div className="panel-heading">
                  <span>Plan</span>
                  <small>{run.contract.kind}</small>
                </div>
                <p>{run.current_plan ?? "The agent has not published a plan yet."}</p>
                <div className="budget">
                  <label>
                    Steps
                    <progress
                      value={run.budget_usage.steps_used}
                      max={run.config.budget.max_steps}
                    />
                    <small>
                      {run.budget_usage.steps_used}/{run.config.budget.max_steps}
                    </small>
                  </label>
                  <label>
                    Tool calls
                    <progress
                      value={run.budget_usage.tool_calls_used}
                      max={run.config.budget.max_tool_calls}
                    />
                    <small>
                      {run.budget_usage.tool_calls_used}/{run.config.budget.max_tool_calls}
                    </small>
                  </label>
                </div>
              </section>

              <section className="panel controls-panel">
                <div className="panel-heading">
                  <span>Controls</span>
                  <small>state v{run.state_version}</small>
                </div>
                <div className="control-grid">
                  <button type="button" onClick={() => command("cancel")}>Cancel</button>
                  <button type="button" onClick={() => command("resume")}>Resume</button>
                  {run.status === "RECONCILIATION_REQUIRED" && (
                    <>
                      <button
                        type="button"
                        onClick={() =>
                          command("reconcile", {
                            resolution: "accept_current_workspace",
                            reason: "Accepted current workspace in console",
                          })
                        }
                      >
                        Accept workspace
                      </button>
                      <button
                        className="danger-outline"
                        type="button"
                        onClick={() =>
                          command("reconcile", { resolution: "abort", reason: "Aborted in console" })
                        }
                      >
                        Abort run
                      </button>
                    </>
                  )}
                </div>
                <dl className="revision-list">
                  <div>
                    <dt>Checkpoint</dt>
                    <dd>{run.checkpoint_id ?? "—"}</dd>
                  </div>
                  <div>
                    <dt>Workspace</dt>
                    <dd>{shortHash(run.workspace_revision)}</dd>
                  </div>
                  <div>
                    <dt>Workspace path</dt>
                    <dd title={run.config.workspace_root}>{run.config.workspace_root}</dd>
                  </div>
                </dl>
              </section>
            </div>

            <section className="panel">
              <div className="panel-heading">
                <span>Execution trace</span>
                <small>{run.steps.length} steps</small>
              </div>
              <div className="trace">
                {run.steps.map((step, index) => (
                  <article key={index}>
                    <span className="trace-index">{String(step.step ?? index + 1).padStart(2, "0")}</span>
                    <div>
                      <strong>{String(step.status ?? "RUNNING")}</strong>
                      <p>{String(step.model_output ?? "No model narrative")}</p>
                      {Array.isArray(step.tool_calls) && step.tool_calls.length > 0 && (
                        <code>{step.tool_calls.map((call) => String((call as Record<string, unknown>).name)).join(" · ")}</code>
                      )}
                    </div>
                  </article>
                ))}
                {!run.steps.length && <p className="empty">Waiting for the first model step.</p>}
              </div>
            </section>

            <section className="panel">
              <div className="panel-heading">
                <span>Tool calls &amp; gate checks</span>
                <small>{toolCallAudit.length} grouped calls</small>
              </div>
              <div className="tool-audit-list">
                {toolCallAudit.map((item) => (
                  <article className="tool-audit-card" key={item.toolCallId}>
                    <header>
                      <div>
                        <strong>{item.toolName}</strong>
                        <code>{item.toolCallId}</code>
                      </div>
                      <span className={`decision ${item.decision}`}>{item.code}</span>
                    </header>
                    {item.argumentsValue && (
                      <details>
                        <summary>Arguments</summary>
                        <pre>{JSON.stringify(item.argumentsValue, null, 2)}</pre>
                      </details>
                    )}
                    <div className="check-columns">
                      <div>
                        <h3>Before execution</h3>
                        {item.preChecks.length ? (
                          item.preChecks.map((check, index) => (
                            <p className={check.ok ? "check ok" : "check warn"} key={index}>
                              <span>{check.ok ? "PASS" : "STOP"}</span>
                              <strong>{String(check.name ?? "check")}</strong>
                              <small>{JSON.stringify(check)}</small>
                            </p>
                          ))
                        ) : (
                          <p className="empty">Rejected before emitting check details.</p>
                        )}
                      </div>
                      <div>
                        <h3>After execution</h3>
                        {item.postChecks.length ? (
                          item.postChecks.map((check, index) => (
                            <p className={check.ok ? "check ok" : "check warn"} key={index}>
                              <span>{check.ok ? "PASS" : "FAIL"}</span>
                              <strong>{String(check.name ?? "check")}</strong>
                              <small>{JSON.stringify(check)}</small>
                            </p>
                          ))
                        ) : (
                          <p className="empty">No post-execution check recorded.</p>
                        )}
                      </div>
                    </div>
                    <div className="tool-event-line">
                      {item.events.map((event) => (
                        <span key={event.seq}>
                          #{event.seq} {event.event}
                          {event.code ? ` · ${event.code}` : ""}
                        </span>
                      ))}
                    </div>
                  </article>
                ))}
                {!toolCallAudit.length && (
                  <p className="empty">No tool calls have been recorded for this run.</p>
                )}
              </div>
            </section>

            <section className="panel">
              <div className="panel-heading">
                <span>Evidence</span>
                <small>{run.evidence.length} records</small>
              </div>
              <div className="evidence-grid">
                {run.evidence.map((item) => (
                  <article className={item.ok ? "" : "failed"} key={item.evidence_id}>
                    <span>{item.kind}</span>
                    <strong>{item.path ?? item.summary ?? item.evidence_id}</strong>
                    <small>{shortHash(item.content_hash)}</small>
                    {item.artifact_id && (
                      <a href={artifactUrl(run.run_id, item.artifact_id)} target="_blank" rel="noreferrer">
                        Open artifact ↗
                      </a>
                    )}
                  </article>
                ))}
                {!run.evidence.length && <p className="empty">No evidence captured yet.</p>}
              </div>
            </section>

            <section className="panel audit-panel">
              <div className="panel-heading audit-heading">
                <div>
                  <span>Audit ledger</span>
                  <small>hash-chained · append only</small>
                </div>
                <input
                  aria-label="Filter audit"
                  placeholder="Filter tool call, rule, decision…"
                  value={auditQuery}
                  onChange={(event) => setAuditQuery(event.target.value)}
                />
                <a
                  className="export-link"
                  href={`/api/runs/${encodeURIComponent(run.run_id)}/audit/export`}
                >
                  Export JSONL
                </a>
              </div>
              <div className="audit-table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Time</th>
                      <th>Actor</th>
                      <th>Event</th>
                      <th>Decision</th>
                      <th>Tool call</th>
                      <th>Hash</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredAudit.map((item) => (
                      <tr key={item.seq}>
                        <td>{item.seq}</td>
                        <td>{formatTime(item.timestamp)}</td>
                        <td>{item.actor}</td>
                        <td>
                          <strong>{item.event}</strong>
                          <small>{item.code ?? item.rule ?? ""}</small>
                        </td>
                        <td>
                          <span className={`decision ${item.decision ?? ""}`}>
                            {item.decision ?? "—"}
                          </span>
                        </td>
                        <td title={item.tool_call_id ?? undefined}>
                          {item.tool_call_id ?? "—"}
                        </td>
                        <td title={item.event_hash}>{shortHash(item.event_hash)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            {run.final_answer != null && (
              <section className="final-answer">
                <span className="eyebrow">FINAL ANSWER</span>
                <p>{typeof run.final_answer === "string" ? run.final_answer : JSON.stringify(run.final_answer)}</p>
              </section>
            )}
          </>
        )}
      </main>
      {deleteCandidate && (
        <div className="modal-backdrop" role="presentation">
          <section className="delete-modal" role="dialog" aria-modal="true" aria-labelledby="delete-title">
            <span className="eyebrow alert">ARCHIVE RUN</span>
            <h2 id="delete-title">Delete this run?</h2>
            <p>{deleteCandidate.task}</p>
            <code>{deleteCandidate.run_id}</code>
            <p className="modal-note">
              State, checkpoints, artifacts and audit logs move to the local trash directory.
            </p>
            <div className="modal-actions">
              <button type="button" onClick={() => setDeleteCandidate(null)}>
                Cancel
              </button>
              <button className="danger-action" type="button" onClick={() => void confirmDelete()}>
                Move to trash
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
