import type { Cell } from "../lib/resultBlocks";

export interface DatasetFilter {
  field: string;
  state_path: string;
  all_value?: string;
}

export interface ChartMetric {
  field: string;
  series: string;
  agg: "sum" | "avg" | "count" | "min" | "max";
}

export interface ChartDataset {
  records: Record<string, Cell>[];
  filters: DatasetFilter[];
  group_by: string;
  group_order?: string[];
  metrics: ChartMetric[];
}

export interface TableDataset {
  records: Record<string, Cell>[];
  filters: DatasetFilter[];
  column_fields: string[];
}

function scalarFilterStr(val: Cell): string {
  if (typeof val === "boolean") return val ? "true" : "false";
  return String(val);
}

function roundHalfUp(value: number, digits: number): number {
  const factor = 10 ** digits;
  const rounded = Math.floor(value * factor + 0.5) / factor;
  return Object.is(rounded, -0) ? 0 : rounded;
}

function compareCodePoints(a: string, b: string): number {
  if (a === b) return 0;
  let i = 0;
  while (i < a.length && i < b.length) {
    const cpA = a.codePointAt(i)!;
    const cpB = b.codePointAt(i)!;
    if (cpA !== cpB) return cpA - cpB;
    i += cpA > 0xffff ? 2 : 1;
  }
  return a.length - b.length;
}

export function filterDatasetRecords(
  records: Record<string, Cell>[],
  filters: DatasetFilter[],
  getState: (path: string) => unknown,
): Record<string, Cell>[] {
  const active: [string, string][] = [];
  for (const flt of filters) {
    const allValue = flt.all_value ?? "all";
    const val = getState(flt.state_path);
    if (val !== undefined && val !== null && val !== allValue) {
      active.push([flt.field, scalarFilterStr(val as Cell)]);
    }
  }
  if (!active.length) return records;
  return records.filter((rec) =>
    active.every(([field, target]) => {
      const val = rec[field];
      return val !== undefined && val !== null && scalarFilterStr(val) === target;
    }),
  );
}

export function computeChartRows(
  dataset: ChartDataset,
  getState: (path: string) => unknown,
): [string, ...(number | null)[]][] {
  const filtered = filterDatasetRecords(dataset.records, dataset.filters, getState);
  const buckets = new Map<string, Record<string, Cell>[]>();
  for (const rec of filtered) {
    const rawGroup = rec[dataset.group_by];
    if (typeof rawGroup !== "string" || !rawGroup.trim()) continue;
    const list = buckets.get(rawGroup);
    if (list) list.push(rec);
    else buckets.set(rawGroup, [rec]);
  }

  const orderedGroups: string[] = [];
  const seen = new Set<string>();
  for (const name of dataset.group_order ?? []) {
    if (buckets.has(name) && !seen.has(name)) {
      orderedGroups.push(name);
      seen.add(name);
    }
  }
  for (const name of [...buckets.keys()].sort(compareCodePoints)) {
    if (!seen.has(name)) orderedGroups.push(name);
  }

  return orderedGroups.map((group) => {
    const groupRecs = buckets.get(group)!;
    const values = dataset.metrics.map((metric) => {
      if (metric.agg === "count") {
        return groupRecs.filter((r) => metric.field === "*" || (r[metric.field] !== undefined && r[metric.field] !== null)).length;
      }
      const nums = groupRecs
        .map((r) => r[metric.field])
        .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
      if (!nums.length) return null;
      let val: number;
      if (metric.agg === "sum") {
        const total = nums.reduce((acc, n) => acc + n, 0);
        val = nums.every(Number.isInteger) ? total : roundHalfUp(total, 6);
      } else if (metric.agg === "avg") {
        val = roundHalfUp(nums.reduce((acc, n) => acc + n, 0) / nums.length, 4);
      } else if (metric.agg === "min") {
        val = Math.min(...nums);
      } else {
        val = Math.max(...nums);
      }
      return Number.isFinite(val) ? val : null;
    });
    return [group, ...values];
  });
}

export function computeTableRows(
  dataset: TableDataset,
  getState: (path: string) => unknown,
): Cell[][] {
  const filtered = filterDatasetRecords(dataset.records, dataset.filters, getState);
  return filtered.map((rec) => dataset.column_fields.map((col) => rec[col] ?? null));
}
