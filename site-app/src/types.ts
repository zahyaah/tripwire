// The data `tripwire tau site` embeds in each page (src/tripwire/report/tau_site.py).
// Python owns these shapes; keep this file in step with `_index_data` and `_episode_data`.

export type GateViolation = {check: string; delta: string; detail: string};

export type SummaryRow = {
  config: string;
  agent_model: string;
  tasks: number;
  episodes: number;
  pass_k: Record<string, number | null>;
  pass_k_tasks: Record<string, number>;
  mean_agent_tokens_per_task: number;
  p95_agent_call_latency_ms: number;
  gate: {passed: boolean; violations: GateViolation[]} | null;
};

export type TrialCell = {trial: number; succeeded: boolean; href: string};
export type TaskRow = {domain: string; task_id: string; trials: TrialCell[]};
export type ConfigSection = {config: string; tasks: TaskRow[]};

export type IndexData = {
  page: 'index';
  has_gates: boolean;
  groups: SummaryRow[];
  sections: ConfigSection[];
};

export type Turn = {
  kind: 'user' | 'agent' | 'tool' | 'failed';
  text: string;
  tool_name: string;
  arguments: string;
  error: boolean;
};

export type FailedCheck = {assertion_id: string; expected: string; actual: string};

export type EpisodeData = {
  page: 'episode';
  index_href: string;
  episode: {
    run_id: string;
    config: string;
    domain: string;
    task_id: string;
    trial: number;
    reward: number | null;
    succeeded: boolean;
  };
  checks: {total: number; failed: FailedCheck[]} | null;
  turns: Turn[];
};

export type PageData = IndexData | EpisodeData;
