import { FormEvent, useEffect, useMemo, useState } from "react";

import {
  artifactUrl,
  createRun,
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

  const refreshRuns = async () => {
    try {
      const rows = await listRuns();
      setRuns(rows);
      if (!selectedId && rows[0]) setSelectedId(rows[0].run_id);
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
        <nav className="run-list" aria-label="Runs">
          {runs.map((item, index) => (
            <button
              type="button"
              key={item.run_id}
              className={selectedId === item.run_id ? "selected" : ""}
              onClick={() => setSelectedId(item.run_id)}
            >
              <span className="run-index">{String(index + 1).padStart(2, "0")}</span>
              <span className="run-copy">
                <strong>{item.task}</strong>
                <small>
                  {item.status} · v{item.state_version}
                </small>
              </span>
            </button>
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
    </div>
  );
}
