"use client";

import React from "react";
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceLine,
  Cell,
} from "recharts";

export interface AdverseImpactGroup {
  group: string;
  total: number;
  selected: number;
  selection_rate: number;
  adverse_impact_ratio: number;
  violates_four_fifths_rule?: boolean;
}

interface AdverseImpactChartProps {
  groups: AdverseImpactGroup[];
}

export function AdverseImpactChart({ groups }: AdverseImpactChartProps) {
  if (!groups || groups.length === 0) return null;

  const chartData = groups.map((g) => ({
    name: g.group,
    selectionPct: Number((g.selection_rate * 100).toFixed(1)),
    impactRatioPct: Number((g.adverse_impact_ratio * 100).toFixed(1)),
    violates: Boolean(g.violates_four_fifths_rule),
  }));

  return (
    <div
      data-testid="adverse-impact-recharts"
      className="w-full h-60 rounded-xl border border-border/60 bg-muted/20 p-3"
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={chartData} margin={{ top: 12, right: 16, left: -12, bottom: 4 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" opacity={0.5} />
          <XAxis
            dataKey="name"
            tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            domain={[0, 100]}
            unit="%"
            tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
            axisLine={false}
            tickLine={false}
          />
          <Tooltip
            formatter={(val, name) => [
              `${val}%`,
              name === "impactRatioPct" ? "Adverse Impact Ratio" : "Selection Rate",
            ]}
            contentStyle={{
              backgroundColor: "hsl(var(--card))",
              borderColor: "hsl(var(--border))",
              borderRadius: "0.75rem",
              fontSize: "12px",
            }}
          />
          <ReferenceLine
            y={80}
            stroke="#ef4444"
            strokeDasharray="4 4"
            label={{
              value: "EEOC 80% 4/5ths Threshold",
              position: "insideTopRight",
              fill: "#ef4444",
              fontSize: 10,
            }}
          />
          <Bar dataKey="impactRatioPct" name="impactRatioPct" radius={[6, 6, 0, 0]} maxBarSize={44}>
            {chartData.map((entry, index) => (
              <Cell
                key={`cell-${index}`}
                fill={entry.violates ? "#ef4444" : "#2563eb"}
              />
            ))}
          </Bar>
          <Bar
            dataKey="selectionPct"
            name="selectionPct"
            fill="#10b981"
            radius={[6, 6, 0, 0]}
            maxBarSize={44}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export default AdverseImpactChart;
