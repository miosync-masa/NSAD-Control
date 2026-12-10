import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
import {
  GridComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([
  LineChart, BarChart, HeatmapChart, ScatterChart, GridComponent, MarkAreaComponent, MarkLineComponent,
  MarkPointComponent, TooltipComponent, VisualMapComponent, CanvasRenderer,
]);

export type Option = echarts.EChartsCoreOption;

interface Props {
  option: Option;
  className?: string;
  onRowClick?: (row: number) => void;
}

/** Thin ECharts host.  Options are replaced wholesale so stale marks never linger. */
export function EChart({ option, className, onRowClick }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const clickRef = useRef(onRowClick);
  clickRef.current = onRowClick;

  useEffect(() => {
    if (!host.current) return;
    const instance = echarts.init(host.current, undefined, { renderer: "canvas" });
    chart.current = instance;
    const observer = new ResizeObserver(() => instance.resize());
    observer.observe(host.current);
    instance.getZr().on("click", (event) => {
      if (!clickRef.current) return;
      const point = instance.convertFromPixel({ gridIndex: 0 }, [event.offsetX, event.offsetY]);
      if (point && Number.isFinite(point[0])) clickRef.current(Math.round(point[0]));
    });
    return () => {
      observer.disconnect();
      instance.dispose();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    chart.current?.setOption(option, { notMerge: true, lazyUpdate: true });
  }, [option]);

  return <div ref={host} className={className ?? "chart"} />;
}

export const AXIS_STYLE = {
  axisLine: { lineStyle: { color: "#24443a" } },
  axisLabel: { color: "#6f8f84", fontFamily: "IBM Plex Mono", fontSize: 10 },
  splitLine: { lineStyle: { color: "#132a22" } },
};
