import { Children, createContext, lazy, Suspense, useContext, useId, useMemo, useState } from "react";
import { defineCatalog, type ValidationCheck } from "@json-render/core";
import { defineRegistry, type BaseComponentProps, useBoundProp, useFieldValidation, useStateStore } from "@json-render/react";
import { schema } from "@json-render/react/schema";
import { Alert, Button, Card, Checkbox, Divider, Input, Radio, Select, Slider, Switch, Tabs, Tag } from "antd";
import { z } from "zod";
import { useKnowledgeSourceAllow } from "../components/KnowledgeCitationProvider";
import { MarkdownLink } from "../components/Markdown";
import { ResultRenderBoundary } from "../components/ResultRenderBoundary";
import { ResultSources } from "../components/ResultSources";
import { ResultTable } from "../components/ResultTable";
import { TextDiff } from "../components/TextDiff";
import { knowledgeReferenceKey, parseKnowledgeTextReference } from "../lib/knowledgeCitation";
import type { Cell, Chart } from "../lib/resultBlocks";
import { computeChartRows, computeTableRows, filterDatasetRecords, type ChartDataset, type TableDataset } from "./dataset";

const ResultChartCanvas = lazy(() => import("../components/ResultChartCanvas"));

/** 仅在表单正在提交/待确认重试或外层全局忙碌时置 true，历史完成卡的本地探索始终保持可交互。 */
export const FormBusyContext = createContext(false);

const GAP_PX: Record<string, number> = { none: 0, sm: 8, md: 12, lg: 16, xl: 24 };
const MAX_WIDTH_PX: Record<string, string> = { sm: "420px", md: "600px", lg: "800px", full: "100%" };
const ALIGN_MAP: Record<string, string> = { start: "flex-start", center: "center", end: "flex-end", stretch: "stretch" };
const JUSTIFY_MAP: Record<string, string> = {
  start: "flex-start",
  center: "center",
  end: "flex-end",
  between: "space-between",
  around: "space-around",
};

function CardComponent({ props, children }: BaseComponentProps<{
  title?: string | null;
  description?: string | null;
  maxWidth?: "sm" | "md" | "lg" | "full" | null;
  centered?: boolean | null;
}>) {
  const maxWidth = props.maxWidth ? MAX_WIDTH_PX[props.maxWidth] : undefined;
  return (
    <Card
      size="small"
      className="mc-genui-card"
      title={props.title ?? undefined}
      style={{
        maxWidth,
        marginInline: props.centered ? "auto" : undefined,
      }}
    >
      {props.description ? <p className="mc-genui-muted">{props.description}</p> : null}
      <div className="mc-genui-stack" style={{ flexDirection: "column", gap: 12 }}>{children}</div>
    </Card>
  );
}

function StackComponent({ props, children }: BaseComponentProps<{
  direction?: "horizontal" | "vertical" | null;
  gap?: "none" | "sm" | "md" | "lg" | "xl" | null;
  align?: "start" | "center" | "end" | "stretch" | null;
  justify?: "start" | "center" | "end" | "between" | "around" | null;
}>) {
  const horizontal = props.direction === "horizontal";
  return (
    <div
      className={`mc-genui-stack${horizontal ? " is-horizontal" : ""}`}
      style={{
        flexDirection: horizontal ? "row" : "column",
        flexWrap: horizontal ? "wrap" : undefined,
        gap: GAP_PX[props.gap ?? "md"] ?? 12,
        alignItems: props.align ? ALIGN_MAP[props.align] : undefined,
        justifyContent: props.justify ? JUSTIFY_MAP[props.justify] : undefined,
      }}
    >
      {children}
    </div>
  );
}

function GridComponent({ props, children }: BaseComponentProps<{
  columns?: number | null;
  gap?: "sm" | "md" | "lg" | "xl" | null;
}>) {
  const cols = Math.min(6, Math.max(1, props.columns ?? 2));
  return (
    <div
      className="mc-genui-grid"
      style={{
        ["--mc-gu-cols" as string]: String(cols),
        gap: GAP_PX[props.gap ?? "md"] ?? 12,
      }}
    >
      {children}
    </div>
  );
}

function SeparatorComponent({ props }: BaseComponentProps<{ orientation?: "horizontal" | "vertical" | null }>) {
  return <Divider orientation={props.orientation === "vertical" ? "vertical" : "horizontal"} style={{ margin: "4px 0" }} />;
}

function TabsComponent({ props, children, bindings }: BaseComponentProps<{
  tabs: { value: string; label: string }[];
  value?: string | null;
  defaultValue?: string | null;
}>) {
  const [value, setValue] = useBoundProp(props.value ?? undefined, bindings?.value);
  const panels = Children.toArray(children);
  const items = props.tabs.map((tab, index) => ({
    key: tab.value,
    label: tab.label,
    children: panels[index],
  }));
  const bound = Boolean(bindings?.value);
  return (
    <Tabs
      className="mc-genui-tabs-root"
      size="small"
      activeKey={bound ? (value ?? props.defaultValue ?? props.tabs[0]?.value) : undefined}
      defaultActiveKey={props.value ?? props.defaultValue ?? props.tabs[0]?.value}
      onChange={bound ? (next) => setValue(next) : undefined}
      items={items}
    />
  );
}

function HeadingComponent({ props }: BaseComponentProps<{ text: string; level?: "h1" | "h2" | "h3" | "h4" | null }>) {
  const TagName = props.level ?? "h3";
  return <TagName className={`mc-genui-heading mc-genui-heading-${TagName}`}>{props.text}</TagName>;
}

function TextComponent({ props }: BaseComponentProps<{ text: string; variant?: "body" | "caption" | "muted" | "lead" | "code" | null }>) {
  const variant = props.variant ?? "body";
  if (variant === "code") return <code className="mc-genui-code">{props.text}</code>;
  return <p className={`mc-genui-text mc-genui-text-${variant}`}>{props.text}</p>;
}

function BadgeComponent({ props }: BaseComponentProps<{ text: string; variant?: "default" | "secondary" | "destructive" | "outline" | null }>) {
  const color = props.variant === "destructive" ? "error" : props.variant === "default" ? "blue" : "default";
  return <Tag color={color} className="mc-genui-badge">{props.text}</Tag>;
}

function AlertComponent({ props }: BaseComponentProps<{
  title: string;
  message?: string | null;
  type?: "info" | "success" | "warning" | "error" | null;
}>) {
  return <Alert type={props.type ?? "info"} title={props.title} description={props.message ?? undefined} showIcon />;
}

function ChartResult({ chart, detailColumns, detailRows }: {
  chart: Chart;
  detailColumns?: string[];
  detailRows?: Cell[][];
}) {
  const resolvedColumns = detailColumns ?? [chart.x_label, ...chart.series.map((name) => `${name}（${chart.unit}）`)];
  const resolvedRows = detailRows ?? chart.rows;
  return (
    <section className="result-card">
      <p className="result-title">{chart.title}</p>
      {chart.rows.length ? (
        <ResultRenderBoundary>
          <Suspense fallback={<p role="status">正在加载图表…</p>}>
            <ResultChartCanvas chart={chart} />
          </Suspense>
        </ResultRenderBoundary>
      ) : (
        <p role="status" className="result-muted">没有符合条件的数据</p>
      )}
      <p className="result-muted">横轴：{chart.x_label} · 单位：{chart.unit}</p>
      {chart.note ? <p>{chart.note}</p> : null}
      <ResultSources items={chart.sources} />
      {resolvedRows.length ? (
        <details className="result-details">
          <summary>{detailRows ? "查看筛选后的明细" : "查看绘图数据"}（{resolvedRows.length} 行）</summary>
          <ResultTable title={chart.title} columns={resolvedColumns} rows={resolvedRows} />
        </details>
      ) : null}
    </section>
  );
}

function ChartComponent({ props }: BaseComponentProps<Chart & { dataset?: ChartDataset }>) {
  const store = useStateStore();
  const state = store.getSnapshot();
  const computed = useMemo(() => {
    const ds = props.dataset;
    if (!ds) return { chart: props, detailColumns: undefined, detailRows: undefined };
    const getState = (path: string) => store.get(path);
    const rows = computeChartRows(ds, getState);
    const filtered = filterDatasetRecords(ds.records, ds.filters, getState);
    const fields = [ds.group_by, ...ds.filters.map((f) => f.field), ...ds.metrics.map((m) => m.field)]
      .filter((field, idx, arr) => field !== "*" && arr.indexOf(field) === idx);
    return {
      chart: { ...props, rows },
      detailColumns: fields,
      detailRows: filtered.map((rec) => fields.map((f) => rec[f] ?? null)),
    };
    // state 变化触发重算
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props, state, store]);
  return <ChartResult chart={computed.chart} detailColumns={computed.detailColumns} detailRows={computed.detailRows} />;
}

function TableComponent({ props }: BaseComponentProps<{
  title: string;
  columns: string[];
  rows: Cell[][];
  dataset?: TableDataset;
}>) {
  const store = useStateStore();
  const state = store.getSnapshot();
  const rows = useMemo(() => {
    if (!props.dataset) return props.rows;
    return computeTableRows(props.dataset, (path) => store.get(path));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.dataset, props.rows, state, store]);
  return (
    <section className="result-card">
      <p className="result-title">{props.title}</p>
      {rows.length ? <ResultTable title={props.title} columns={props.columns} rows={rows} />
        : <p role="status" className="result-muted">没有符合条件的数据</p>}
    </section>
  );
}

function DiffComponent({ props }: BaseComponentProps<{ file_name: string; before: string; after: string }>) {
  const [expanded, setExpanded] = useState(true);
  return (
    <section className="result-card">
      <Button size="small" aria-expanded={expanded} onClick={() => setExpanded((previous) => !previous)}>
        {props.file_name}
      </Button>
      {expanded && <TextDiff before={props.before} after={props.after} fileName={props.file_name} />}
    </section>
  );
}

function ButtonComponent({ props, emit, loading }: BaseComponentProps<{
  label: string;
  variant?: "primary" | "secondary" | "danger" | null;
  disabled?: boolean | null;
}>) {
  const busy = useContext(FormBusyContext);
  const type = props.variant === "primary" ? "primary" : "default";
  return (
    <Button
      htmlType="button"
      type={type}
      danger={props.variant === "danger"}
      disabled={Boolean(props.disabled || busy)}
      loading={Boolean(loading)}
      onClick={() => emit("press")}
    >
      {props.label}
    </Button>
  );
}

function LinkComponent({ props }: BaseComponentProps<{ href: string; label: string }>) {
  const allowed = useKnowledgeSourceAllow();
  const origin = window.location.origin;
  if (
    parseKnowledgeTextReference(props.href, origin).kind !== "not-knowledge"
    || props.href.startsWith("/api/knowledge-bases/")
  ) {
    const key = knowledgeReferenceKey(props.href, origin);
    if (!key || !allowed?.has(key)) return <span>{props.label}</span>;
  }
  return <MarkdownLink href={props.href}>{props.label}</MarkdownLink>;
}

function useValidationControl(
  bindingPath: string | undefined,
  checks: ValidationCheck[] | null | undefined,
  validateOn: "change" | "blur" | "submit" | null | undefined,
) {
  const mode = validateOn ?? "change";
  const enabled = Boolean(bindingPath && checks?.length);
  const { errors, validate } = useFieldValidation(
    bindingPath ?? "",
    enabled ? { checks: checks ?? [], validateOn: mode } : undefined,
  );
  return { mode, enabled, errors, validate };
}

function useControlState<T>(
  propValue: T | null | undefined,
  bindingPath: string | undefined,
  fallback: T,
): [T, (next: T) => void] {
  const [boundValue, setBoundValue] = useBoundProp<T>(propValue ?? undefined, bindingPath);
  const [localValue, setLocalValue] = useState<T>(() => propValue ?? fallback);
  const bound = Boolean(bindingPath);
  return [bound ? (boundValue ?? fallback) : localValue, bound ? setBoundValue : setLocalValue];
}

function InputComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name: string;
  type?: "text" | "email" | "number" | null;
  placeholder?: string | null;
  value?: string | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const [value, setValue] = useControlState<string>(props.value, bindings?.value, "");
  const busy = useContext(FormBusyContext);
  const id = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.value, props.checks, props.validateOn);
  return (
    <div className="mc-genui-field">
      {props.label ? <label htmlFor={id} className="mc-genui-label">{props.label}</label> : null}
      <Input
        id={id}
        type={props.type ?? "text"}
        placeholder={props.placeholder ?? undefined}
        value={value}
        disabled={busy}
        status={errors.length ? "error" : undefined}
        onChange={(e) => {
          setValue(e.target.value);
          if (enabled && mode === "change") validate();
          emit("change");
        }}
        onBlur={() => {
          if (enabled && mode === "blur") validate();
          emit("blur");
        }}
      />
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function TextareaComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name: string;
  placeholder?: string | null;
  rows?: number | null;
  value?: string | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const [value, setValue] = useControlState<string>(props.value, bindings?.value, "");
  const busy = useContext(FormBusyContext);
  const id = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.value, props.checks, props.validateOn);
  return (
    <div className="mc-genui-field">
      {props.label ? <label htmlFor={id} className="mc-genui-label">{props.label}</label> : null}
      <Input.TextArea
        id={id}
        rows={props.rows ?? 3}
        placeholder={props.placeholder ?? undefined}
        value={value}
        disabled={busy}
        status={errors.length ? "error" : undefined}
        onChange={(e) => {
          setValue(e.target.value);
          if (enabled && mode === "change") validate();
          emit("change");
        }}
        onBlur={() => {
          if (enabled && mode === "blur") validate();
          emit("blur");
        }}
      />
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function SelectComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name: string;
  options: string[];
  option_labels?: Record<string, string> | null;
  placeholder?: string | null;
  value?: string | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const [value, setValue] = useControlState<string>(props.value, bindings?.value, "");
  const busy = useContext(FormBusyContext);
  const id = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.value, props.checks, props.validateOn);
  const options = (props.options ?? []).map((opt) => ({
    value: opt,
    label: props.option_labels?.[opt] ?? opt,
  }));
  return (
    <div className="mc-genui-field">
      {props.label ? <label htmlFor={id} className="mc-genui-label">{props.label}</label> : null}
      <Select
        id={id}
        value={value || undefined}
        placeholder={props.placeholder ?? "请选择"}
        disabled={busy}
        status={errors.length ? "error" : undefined}
        options={options}
        getPopupContainer={(node) => (node.closest(".chat-scroll") as HTMLElement | null) ?? document.body}
        onChange={(next) => {
          setValue(next);
          if (enabled && mode === "change") validate();
          emit("change");
        }}
        onBlur={() => {
          if (enabled && mode === "blur") validate();
          emit("blur");
        }}
      />
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function RadioComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name?: string | null;
  options: string[];
  option_labels?: Record<string, string> | null;
  value?: string | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const options = (props.options ?? []).map((opt) => String(opt ?? ""));
  const [value, setValue] = useControlState<string>(props.value, bindings?.value, options[0] ?? "");
  const busy = useContext(FormBusyContext);
  const labelId = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.value, props.checks, props.validateOn);
  return (
    <div className="mc-genui-field" role="group" aria-labelledby={props.label ? labelId : undefined}>
      {props.label ? <span id={labelId} className="mc-genui-label">{props.label}</span> : null}
      <Radio.Group
        className="mc-genui-radio-group"
        value={value}
        disabled={busy}
        onChange={(e) => {
          setValue(String(e.target.value));
          if (enabled && mode === "change") validate();
          emit("change");
        }}
        onBlur={() => {
          if (enabled && mode === "blur") validate();
          emit("blur");
        }}
      >
        {options.map((opt) => (
          <Radio key={opt} value={opt}>{props.option_labels?.[opt] ?? opt}</Radio>
        ))}
      </Radio.Group>
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function CheckboxComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name: string;
  checked?: boolean | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const [checked, setChecked] = useControlState<boolean>(props.checked, bindings?.checked, false);
  const busy = useContext(FormBusyContext);
  const id = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.checked, props.checks, props.validateOn);
  return (
    <div className="mc-genui-field">
      <Checkbox
        id={id}
        checked={Boolean(checked)}
        disabled={busy}
        onChange={(e) => {
          setChecked(e.target.checked);
          if (enabled && mode === "change") validate();
          emit("change");
        }}
        onBlur={() => {
          if (enabled && mode === "blur") validate();
          emit("blur");
        }}
      >
        {props.label ?? props.name}
      </Checkbox>
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function SwitchComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  name: string;
  checked?: boolean | null;
  checks?: ValidationCheck[] | null;
  validateOn?: "change" | "blur" | "submit" | null;
}>) {
  const [checked, setChecked] = useControlState<boolean>(props.checked, bindings?.checked, false);
  const busy = useContext(FormBusyContext);
  const id = useId();
  const { mode, enabled, errors, validate } = useValidationControl(bindings?.checked, props.checks, props.validateOn);
  return (
    <div
      className="mc-genui-field mc-genui-switch-row"
      onBlur={() => {
        if (enabled && mode === "blur") validate();
        emit("blur");
      }}
    >
      {props.label ? <label htmlFor={id} className="mc-genui-label">{props.label}</label> : null}
      <Switch
        id={id}
        checked={Boolean(checked)}
        disabled={busy}
        onChange={(next) => {
          setChecked(next);
          if (enabled && mode === "change") validate();
          emit("change");
        }}
      />
      {errors[0] ? <p className="mc-genui-error" role="alert">{errors[0]}</p> : null}
    </div>
  );
}

function SliderComponent({ props, bindings, emit }: BaseComponentProps<{
  label?: string | null;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  value?: number | null;
}>) {
  const min = props.min ?? 0;
  const max = props.max ?? 100;
  const step = props.step ?? 1;
  const [value, setValue] = useControlState<number>(props.value, bindings?.value, min);
  const busy = useContext(FormBusyContext);
  const labelId = useId();
  return (
    <div className="mc-genui-field">
      {props.label ? (
        <div className="mc-genui-slider-head">
          <span id={labelId} className="mc-genui-label">{props.label}</span>
          <span className="mc-genui-muted">{value}</span>
        </div>
      ) : null}
      <Slider
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={busy}
        ariaLabelledByForHandle={props.label ? labelId : undefined}
        tooltip={{ formatter: (v) => `${v ?? ""}` }}
        onChange={(next) => {
          setValue(next);
          emit("change");
        }}
      />
    </div>
  );
}

const catalog = defineCatalog(schema, {
  components: {
    Card: { props: z.custom<Record<string, unknown>>(), slots: ["default"], description: "卡片容器" },
    Stack: { props: z.custom<Record<string, unknown>>(), slots: ["default"], description: "堆叠容器" },
    Grid: { props: z.custom<Record<string, unknown>>(), slots: ["default"], description: "网格容器" },
    Separator: { props: z.custom<Record<string, unknown>>(), description: "分隔线" },
    Tabs: {
      props: z.custom<{
        tabs: { value: string; label: string }[];
        value?: string | null;
        defaultValue?: string | null;
      }>(),
      slots: ["default"],
      description: "标签页",
    },
    Heading: {
      props: z.custom<{ text: string; level?: "h1" | "h2" | "h3" | "h4" | null }>(),
      description: "标题",
    },
    Text: {
      props: z.custom<{ text: string; variant?: "body" | "caption" | "muted" | "lead" | "code" | null }>(),
      description: "文本",
    },
    Badge: {
      props: z.custom<{ text: string; variant?: "default" | "secondary" | "destructive" | "outline" | null }>(),
      description: "徽标",
    },
    Alert: {
      props: z.custom<{ title: string; message?: string | null; type?: "info" | "success" | "warning" | "error" | null }>(),
      description: "提示横幅",
    },
    Chart: { props: z.custom<Chart & { dataset?: ChartDataset }>(), description: "受控数据图表" },
    DataTable: { props: z.custom<{ title: string; columns: string[]; rows: Cell[][]; dataset?: TableDataset }>(), description: "数据表" },
    Diff: { props: z.custom<{ file_name: string; before: string; after: string }>(), description: "文本差异" },
    Button: {
      props: z.custom<{ label: string; variant?: "primary" | "secondary" | "danger" | null; disabled?: boolean | null }>(),
      description: "按钮",
    },
    Link: { props: z.custom<{ href: string; label: string }>(), description: "受控链接" },
    Input: {
      props: z.custom<{
        label?: string | null;
        name: string;
        type?: "text" | "email" | "number" | null;
        placeholder?: string | null;
        value?: string | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "单行输入",
    },
    Textarea: {
      props: z.custom<{
        label?: string | null;
        name: string;
        placeholder?: string | null;
        rows?: number | null;
        value?: string | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "多行输入",
    },
    Select: {
      props: z.custom<{
        label?: string | null;
        name: string;
        options: string[];
        option_labels?: Record<string, string> | null;
        placeholder?: string | null;
        value?: string | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "下拉选择",
    },
    Radio: {
      props: z.custom<{
        label?: string | null;
        name?: string | null;
        options: string[];
        option_labels?: Record<string, string> | null;
        value?: string | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "单选组",
    },
    Checkbox: {
      props: z.custom<{
        label?: string | null;
        name: string;
        checked?: boolean | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "复选框",
    },
    Switch: {
      props: z.custom<{
        label?: string | null;
        name: string;
        checked?: boolean | null;
        checks?: ValidationCheck[] | null;
        validateOn?: "change" | "blur" | "submit" | null;
      }>(),
      description: "开关",
    },
    Slider: {
      props: z.custom<{
        label?: string | null;
        min?: number | null;
        max?: number | null;
        step?: number | null;
        value?: number | null;
      }>(),
      description: "滑块",
    },
  },
  actions: {},
});

export const { registry } = defineRegistry(catalog, {
  components: {
    Card: CardComponent,
    Stack: StackComponent,
    Grid: GridComponent,
    Separator: SeparatorComponent,
    Tabs: TabsComponent,
    Heading: HeadingComponent,
    Text: TextComponent,
    Badge: BadgeComponent,
    Alert: AlertComponent,
    Chart: ChartComponent,
    DataTable: TableComponent,
    Diff: DiffComponent,
    Button: ButtonComponent,
    Link: LinkComponent,
    Input: InputComponent,
    Textarea: TextareaComponent,
    Select: SelectComponent,
    Radio: RadioComponent,
    Checkbox: CheckboxComponent,
    Switch: SwitchComponent,
    Slider: SliderComponent,
  },
});

export const GENUI_COMPONENT_NAMES = Object.keys(registry);
