"use client";

import {
  ColorType,
  CrosshairMode,
  LineSeries,
  TickMarkType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";

import { chartPalette } from "@/features/market/lib/chart-theme";
import { tickLabel } from "@/features/market/lib/candles";
import { price } from "@/features/market/lib/format";
import type { ThemeName } from "@/features/market/lib/heat-color";
import type { StraddlePoint } from "@/features/market/lib/straddle";

type Lines = { straddle: ISeriesApi<"Line">; ce: ISeriesApi<"Line">; pe: ISeriesApi<"Line"> };

/** Three lines on one price scale: the straddle (bold), the call and the put. Draws only. */
export function StraddleChart({
  points,
  theme,
  intraday,
  fitKey,
  visibleBars,
  label,
  onHover,
}: Readonly<{
  points: StraddlePoint[];
  theme: ThemeName;
  intraday: boolean;
  fitKey: string;
  visibleBars: number;
  label: string;
  onHover: (point: StraddlePoint | null) => void;
}>) {
  const host = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const linesRef = useRef<Lines | null>(null);
  const fitted = useRef<string | null>(null);
  const pointsRef = useRef(points);
  const hoverRef = useRef(onHover);
  useEffect(() => {
    hoverRef.current = onHover;
    pointsRef.current = points;
  });

  useEffect(() => {
    const element = host.current;
    if (!element) return;
    const palette = chartPalette("dark");
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: palette.muted, fontSize: 12 },
      grid: { vertLines: { visible: false }, horzLines: { color: palette.grid } },
      rightPriceScale: { borderColor: palette.border },
      timeScale: {
        borderColor: palette.border,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (time: unknown, type: TickMarkType) =>
          typeof time === "number"
            ? tickLabel(time, type === TickMarkType.Time || type === TickMarkType.TimeWithSeconds ? "time" : "day")
            : "",
      },
      crosshair: { mode: CrosshairMode.Normal },
      localization: { priceFormatter: (value: number) => price(value) },
    });
    const common = { priceLineVisible: false, lastValueVisible: true, crosshairMarkerRadius: 3 } as const;
    const lines: Lines = {
      straddle: chart.addSeries(LineSeries, { ...common, lineWidth: 2, title: "Straddle" }),
      ce: chart.addSeries(LineSeries, { ...common, lineWidth: 1, title: "CE" }),
      pe: chart.addSeries(LineSeries, { ...common, lineWidth: 1, title: "PE" }),
    };
    chart.subscribeCrosshairMove((param) => {
      const time = param.time == null ? null : Number(param.time);
      hoverRef.current(time == null ? null : (pointsRef.current.find((p) => p.time === time) ?? null));
    });
    chartRef.current = chart;
    linesRef.current = lines;
    return () => {
      chart.remove();
      chartRef.current = null;
      linesRef.current = null;
      fitted.current = null;
    };
  }, []);

  useEffect(() => {
    const palette = chartPalette(theme);
    chartRef.current?.applyOptions({
      layout: { textColor: palette.muted },
      grid: { horzLines: { color: palette.grid } },
      rightPriceScale: { borderColor: palette.border },
      timeScale: { borderColor: palette.border, timeVisible: intraday },
    });
    const lines = linesRef.current;
    lines?.straddle.applyOptions({ color: palette.sigma1 });
    lines?.ce.applyOptions({ color: palette.up });
    lines?.pe.applyOptions({ color: palette.down });
  }, [theme, intraday]);

  useEffect(() => {
    const chart = chartRef.current;
    const lines = linesRef.current;
    if (!chart || !lines) return;
    const at = (p: StraddlePoint) => p.time as UTCTimestamp;
    lines.straddle.setData(points.map((p) => ({ time: at(p), value: p.straddle })));
    lines.ce.setData(points.map((p) => ({ time: at(p), value: p.ce })));
    lines.pe.setData(points.map((p) => ({ time: at(p), value: p.pe })));
    if (fitted.current !== fitKey && points.length > 0) {
      fitted.current = fitKey;
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, points.length - visibleBars), to: points.length + 4 });
    }
  }, [points, fitKey, visibleBars]);

  return <div ref={host} role="img" aria-label={label} className="min-h-[120px] w-full flex-1 lg:min-h-[96px]" />;
}
