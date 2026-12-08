"use client";

import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { signedRupees } from "@/lib/format";

function fmtInt(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "Not known";
  return Math.round(value).toLocaleString("en-IN");
}

/** 47457865 becomes "4.75 cr", the way traders read it. */
function compactIndian(value: number): string {
  if (value >= 1e7) return `${(value / 1e7).toFixed(2)} cr`;
  if (value >= 1e5) return `${(value / 1e5).toFixed(1)} L`;
  return Math.round(value).toLocaleString("en-IN");
}

export function PayoffChart({
  data,
  underlying,
  spot,
}: Readonly<{ data: { spot: number; pnl: number }[]; underlying: string; spot: number | null }>) {
  return (
    <div className="h-64 w-full text-xs">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--border-soft)" />
          <XAxis
            dataKey="spot"
            type="number"
            domain={["dataMin", "dataMax"]}
            tickFormatter={(v: number) => fmtInt(v)}
            stroke="var(--dim)"
            tickLine={false}
          />
          <YAxis
            tickFormatter={(v: number) => (Math.abs(v) >= 1e5 ? compactIndian(Math.abs(v)).replace(/^/, v < 0 ? "−" : "") : fmtInt(v))}
            stroke="var(--dim)"
            tickLine={false}
            axisLine={false}
            width={64}
          />
          <Tooltip
            formatter={(value) => [signedRupees(Math.round(Number(value))), "Result"]}
            labelFormatter={(label) => `${underlying} at ${fmtInt(Number(label))}`}
            contentStyle={{
              background: "var(--popover)",
              border: "1px solid var(--border)",
              borderRadius: 6,
              color: "var(--text)",
            }}
            itemStyle={{ color: "var(--text)" }}
          />
          <ReferenceLine y={0} stroke="var(--muted)" />
          {spot != null && (
            <ReferenceLine
              x={spot}
              stroke="var(--blue)"
              strokeDasharray="4 4"
              label={{ value: "Now", fill: "var(--blue)", position: "insideTopRight", fontSize: 12 }}
            />
          )}
          <Line type="linear" dataKey="pnl" stroke="var(--text)" dot={false} strokeWidth={2} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
