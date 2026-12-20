/** Types for the scorecard data. Mirrors schema/results.schema.json. */

export type RunStatus = "completed" | "partial" | "not-run" | "failed";
export type TestResult = "pass" | "fail" | "error" | "skip" | "not-run";

export interface RunRecord {
  schema_version: string;
  run: {
    id: string;
    started_at: string;
    finished_at: string;
    run_status: RunStatus;
    command: string | null;
    notes: string[];
    blocked_reason: string | null;
  };
  gateway: {
    id: string;
    name: string;
    version: string | null;
    image: string;
    image_digest: string | null;
    endpoint: string;
    mcp_url: string | null;
  };
  harness: {
    id: string;
    name: string;
    version: string | null;
    adapter: string;
    invocation_status: "confirmed" | "documented-unverified" | "stub";
    source: string;
  };
  host: Record<string, string | number | null>;
  results: Array<{
    test_id: string;
    test_name: string | null;
    group: string | null;
    result: TestResult;
    severity: string | null;
    duration_ms: number | null;
    evidence: Record<string, string | null>;
  }>;
  summary: {
    total: number;
    pass: number;
    fail: number;
    error: number;
    skip: number;
    not_run: number;
    score: number | null;
    availability_score: number | null;
  };
}

export interface ScorecardData {
  schema_version: string;
  generated_at: string;
  run_count: number;
  completed_count: number;
  runs: RunRecord[];
}
