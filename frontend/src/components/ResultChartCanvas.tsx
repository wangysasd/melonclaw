import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import { AriaComponent, GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import type { Chart } from "../lib/resultBlocks";

echarts.use([LineChart, BarChart, GridComponent, LegendComponent, TooltipComponent, AriaComponent, SVGRenderer]);

/** 所有 option 由代码构造；标签只是字符串，不采用 HTML tooltip。 */
export default function ResultChartCanvas({ chart }: { chart: Chart }) {
  const ref = useRef<HTMLDivElement>(null);
  const instanceRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const instance = echarts.init(el, null, { renderer: "svg" });
    instanceRef.current = instance;
    const observer = new ResizeObserver(() => instance.resize());
    observer.observe(el);
    return () => {
      observer.disconnect();
      instance.dispose();
      instanceRef.current = null;
    };
  }, []);

  useEffect(() => {
    const instance = instanceRef.current;
    if (!instance) return;
    instance.setOption(
      {
        animation: false,
        color: ["#0071e3", "#29976b", "#b76d16", "#8860b4", "#c35765", "#348b9c", "#69738a", "#8a8242"],
        textStyle: { fontFamily: "system-ui, sans-serif", fontSize: 14 },
        aria: {
          enabled: true,
          label: {
            description: `${chart.title}，${chart.chart === "line" ? "折线图" : "柱状图"}；横轴：${chart.x_label}，单位：${chart.unit}。详细数据可在下方展开表格查看。`,
          },
        },
        tooltip: { trigger: "axis", renderMode: "richText", confine: true },
        legend: { type: "scroll", bottom: 0, textStyle: { fontSize: 14 } },
        grid: { top: 24, left: 12, right: 16, bottom: 58, containLabel: true },
        xAxis: { type: "category", data: chart.rows.map((row) => row[0]), axisLabel: { hideOverlap: true, fontSize: 14 } },
        yAxis: { type: "value", scale: false, axisLabel: { fontSize: 14 } },
        series: chart.series.map((name, index) => ({
          name,
          type: chart.chart,
          data: chart.rows.map((row) => row[index + 1]),
          connectNulls: false,
          symbolSize: 7,
          barMaxWidth: 40,
        })),
      },
      true,
    );
  }, [chart]);

  return (
    <div
      ref={ref}
      className="result-chart-canvas"
      role="img"
      aria-label={`${chart.title}，${chart.chart === "line" ? "折线图" : "柱状图"}；横轴：${chart.x_label}，单位：${chart.unit}。详细数据可在下方展开表格查看。`}
    />
  );
}
