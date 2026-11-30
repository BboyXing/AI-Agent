import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";

const run = {
  run_id: "run_test",
  task: "Fix the failing test",
  status: "WAITING_APPROVAL",
  state_version: 4,
  step: 1,
  current_plan: "Inspect, patch and test.",
  plan_history: [],
  steps: [],
  evidence: [],
  budget_usage: { steps_used: 1, tool_calls_used: 1 },
  config: {
    budget: {
      max_steps: 20,
      max_tool_calls: 100,
      command_timeout_seconds: 120,
      max_output_bytes: 200000,
    },
    workspace_root: "/tmp/workspace",
  },
  approvals: {
    op_123: {
      operation_id: "op_123",
      digest: "abc",
      tool_name: "write_file",
      arguments: { path: "value.txt", content: "good" },
      workspace_revision: "1234567890",
      status: "pending",
      actor: "user",
    },
  },
  effects: {},
  pending_operation: { operation_id: "op_123" },
  workspace_revision: "1234567890",
  checkpoint_id: "000004",
  stop_reason: null,
  contract: { kind: "repair" },
};

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onerror = null;
  close = vi.fn();
  listeners = new Map<string, EventListener>();

  constructor(public url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, listener: EventListener) {
    this.listeners.set(name, listener);
  }
}

describe("App", () => {
  beforeEach(() => {
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/runs") {
          return new Response(
            JSON.stringify([
              {
                run_id: run.run_id,
                task: run.task,
                status: run.status,
                state_version: run.state_version,
              },
            ]),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.startsWith("/api/runs/run_test/audit")) {
          return new Response("[]", {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify(run), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    FakeEventSource.instances = [];
  });

  it("shows approval risk and submits a state-versioned command", async () => {
    const user = userEvent.setup();
    render(<App />);
    await waitFor(() => expect(screen.getByText("Fix the failing test")).toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "write_file" })).toBeInTheDocument(),
    );
    await user.click(screen.getByText("Approve once"));
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        "/api/runs/run_test/commands",
        expect.objectContaining({
          method: "POST",
          headers: expect.objectContaining({ "Idempotency-Key": expect.any(String) }),
        }),
      );
    });
  });

  it("allows a repository-specific acceptance command", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.clear(screen.getByLabelText("Acceptance profile"));
    await user.type(screen.getByLabelText("Acceptance profile"), "build");
    await user.clear(screen.getByLabelText("Acceptance command"));
    await user.type(screen.getByLabelText("Acceptance command"), "npm run build");
    await user.click(screen.getByRole("button", { name: "Launch agent" }));
    await waitFor(() => {
      const createCall = vi.mocked(fetch).mock.calls.find(
        ([url, init]) =>
          String(url) === "/api/runs" && init?.method === "POST",
      );
      expect(createCall).toBeDefined();
      expect(String(createCall?.[1]?.body)).toContain('"build":["npm","run","build"]');
    });
  });
});
