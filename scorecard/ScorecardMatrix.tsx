"use client";

/**
 * Drop-in matrix for a Next.js (App Router or Pages) app.
 *
 *   import ScorecardMatrix from "@/components/ScorecardMatrix";
 *   import data from "@/data/scorecard.json";       // results/index.json
 *   export default function Page() {
 *     return <ScorecardMatrix data={data} />;
 *   }
 *
 * No dependencies, no CSS import: styles are inline so it drops in without
 * touching your build config. Delete this file if you only need the standalone
 * page.
 */

import type { RunRecord, ScorecardData } from "./types";

const GATEWAY_ORDER = ["docker-mcp-gateway", "contextforge", "microsoft", "agentgateway"];
const HARNESS_ORDER = ["mcpsec", "mcp-attest"];

const colours = {
  pass: "#3fb950",
  fail: "#f85149",
  warn: "#d29922",
  notrun: "#8b949e",
  line: "rgba(127,127,127,0.25)",
};

function latestByPair(runs: RunRecord[]): Map<string, RunRecord> {
  const map = new Map<string, RunRecord>();
  for (const run of runs) {
    const key = `${run.gateway.id}|${run.harness.id}`;
    const prev = map.get(key);
    if (!prev || run.run.started_at > prev.run.started_at) map.set(key, run);
  }
  return map;
}

function Cell({ record }: { record?: RunRecord }) {
  if (!record) {
    return <span style={{ color: colours.notrun, fontSize: 12 }}>no run</span>;
  }
  const executed = record.summary.pass + record.summary.fail;
  if (record.run.run_status !== "completed" || executed === 0) {
    return (
      <span
        title={record.run.blocked_reason ?? "Harness did not produce a result"}
        style={{ color: colours.notrun, fontSize: 12, textTransform: "uppercase", letterSpacing: "0.04em" }}
      >
        not run
      </span>
    );
  }
  const pct = Math.round((record.summary.pass / executed) * 100);
  const colour = pct >= 80 ? colours.pass : pct >= 50 ? colours.warn : colours.fail;
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
      <span style={{ width: 72, height: 6, background: colours.line, borderRadius: 3, overflow: "hidden" }}>
        <span style={{ display: "block", width: `${pct}%`, height: "100%", background: colour }} />
      </span>
      <span style={{ fontVariantNumeric: "tabular-nums", fontSize: 13 }}>
        {record.summary.pass}/{executed}
      </span>
    </span>
  );
}

export default function ScorecardMatrix({ data }: { data: ScorecardData }) {
  const map = latestByPair(data.runs ?? []);
  const gateways = GATEWAY_ORDER.filter((g) => (data.runs ?? []).some((r) => r.gateway.id === g));
  const pending = (data.runs ?? []).length - (data.runs ?? []).filter((r) => r.run.run_status === "completed").length;

  if (!gateways.length) {
    return <p style={{ color: colours.notrun }}>No result files yet.</p>;
  }

  return (
    <div>
      {pending > 0 && (
        <p style={{ borderLeft: `3px solid ${colours.warn}`, padding: "10px 14px", fontSize: 14 }}>
          {pending} of {(data.runs ?? []).length} runs did not complete. Those cells read “not run”, not
          zero, and no score is computed from them.
        </p>
      )}
      <table style={{ borderCollapse: "collapse", width: "100%", fontSize: 14 }}>
        <thead>
          <tr>
            <th style={{ textAlign: "left", padding: "10px 12px", borderBottom: `1px solid ${colours.line}` }}>Gateway</th>
            {HARNESS_ORDER.map((h) => (
              <th key={h} style={{ textAlign: "left", padding: "10px 12px", borderBottom: `1px solid ${colours.line}` }}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {gateways.map((g) => {
            const any = (data.runs ?? []).find((r) => r.gateway.id === g)!;
            return (
              <tr key={g}>
                <td style={{ padding: "10px 12px", borderBottom: `1px solid ${colours.line}`, fontWeight: 600 }}>
                  {any.gateway.name}
                  <small style={{ display: "block", fontWeight: 400, opacity: 0.6 }}>{any.gateway.image}</small>
                </td>
                {HARNESS_ORDER.map((h) => (
                  <td key={h} style={{ padding: "10px 12px", borderBottom: `1px solid ${colours.line}` }}>
                    <Cell record={map.get(`${g}|${h}`)} />
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      <p style={{ fontSize: 12, opacity: 0.6, marginTop: 12 }}>
        Generated {data.generated_at} · schema {data.schema_version}
      </p>
    </div>
  );
}
