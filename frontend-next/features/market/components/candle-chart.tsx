"use client";

import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineStyle,
  TickMarkType,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";

import { chartPalette } from "@/features/market/lib/chart-theme";
import { tickLabel, type ChartBar } from "@/features/market/lib/candles";
import { price } from "@/features/market/lib/format";
import type { ThemeName } from "@/features/market/lib/heat-color";

export type ChartLine = { price: number; title: string; tone: "level" | "sigma1" | "sigma2"; dashed?: boolean };

export type CandleChartProps = Readonly<{
  bars: ChartBar[];
  /** The forming candle with the newest tick applied; moves the last bar without reloading the series. */
  tick?: ChartBar | null;
  lines: ChartLine[];
  theme: ThemeName;
  intraday: boolean;
  /** Changes when the series changes (symbol or interval): the view is refitted then, not on every refresh. */
  fitKey: string;
  visibleBars: number;
  label: string;
  onHover: (bar: ChartBar | null) => void;
}>;

/** lightweight-charts candlesticks with horizontal levels. Draws only; data and levels come in as props. */
export function CandleChart({ bars, tick = null, lines, theme, intraday, fitKey, visibleBars, label, onHover }: CandleChartProps) {
  const host = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const priceLines = useRef<IPriceLine[]>([]);
  const fitted = useRef<string | null>(null);
  const hoverRef = useRef(onHover);
  useEffect(() => {
    hoverRef.current = onHover;
  });

  useEffect(() => {
    const element = host.current;
    if (!element) return;
    const palette = chartPalette("dark");
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: palette.muted, fontSize: 12 },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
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
    const series = chart.addSeries(CandlestickSeries, { borderVisible: false, priceLineVisible: false });
    chart.subscribeCrosshairMove((param) => {
      const point = param.seriesData.get(series) as { open: number; high: number; low: number; close: number } | undefined;
      hoverRef.current(point && param.time != null ? { time: Number(param.time), ...point } : null);
    });
    chartRef.current = chart;
    seriesRef.current = series;
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      priceLines.current = [];
      fitted.current = null;
    };
  }, []);

  useEffect(() => {
    const palette = chartPalette(theme);
    chartRef.current?.applyOptions({
      layout: { textColor: palette.muted },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
      rightPriceScale: { borderColor: palette.border },
      timeScale: { borderColor: palette.border, timeVisible: intraday },
    });
    seriesRef.current?.applyOptions({
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.upWick,
      wickDownColor: palette.downWick,
    });
  }, [theme, intraday]);

  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series) return;
    series.setData(bars.map((bar) => ({ ...bar, time: bar.time as UTCTimestamp })));
    if (fitted.current !== fitKey && bars.length > 0) {
      fitted.current = fitKey;
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - visibleBars), to: bars.length + 4 });
    }
  }, [bars, fitKey, visibleBars]);

  // A tick only moves or starts the last candle: `update` leaves the rest of the series and the view alone.
  useEffect(() => {
    const series = seriesRef.current;
    if (!series || !tick) return;
    series.update({ ...tick, time: tick.time as UTCTimestamp });
  }, [tick, bars]);

  useEffect(() => {
    const series = seriesRef.current;
    if (!series) return;
    const palette = chartPalette(theme);
    priceLines.current.forEach((line) => series.removePriceLine(line));
    priceLines.current = lines.map((line) =>
      series.createPriceLine({
        price: line.price,
        color: line.tone === "sigma1" ? palette.sigma1 : line.tone === "sigma2" ? palette.sigma2 : palette.level,
        lineWidth: 1,
        lineStyle: line.dashed === false ? LineStyle.Solid : LineStyle.Dashed,
        axisLabelVisible: true,
        title: line.title,
      }),
    );
  }, [lines, theme]);

  return <div ref={host} role="img" aria-label={label} className="min-h-[220px] w-full flex-1 lg:min-h-[155px]" />;
}
