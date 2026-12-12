import fs from "node:fs";
import path from "node:path";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { createBoundedCardStore, default as GenUIBlock } from "../src/genui/GenUIBlock";
import { copyGenUI, splitGenUI } from "../src/genui/anchors";
import { computeChartRows, computeTableRows } from "../src/genui/dataset";
import { GENUI_COMPONENT_NAMES } from "../src/genui/registry";
import type { GenUISpec } from "../src/genui/types";
import { INITIAL_CHAT_STATE, reducer, type ChatMessage } from "../src/state/chatStream";

vi.mock("../src/components/ResultChartCanvas", () => ({
  default: ({ chart }: { chart: { rows: unknown } }) => <output>{JSON.stringify(chart.rows)}</output>,
}));

afterEach(cleanup);

const salesRecords = [
  { region: "华东", quarter: "Q1", amount: 70, orders: 7 },
  { region: "华南", quarter: "Q1", amount: 50, orders: 5 },
  { region: "华东", quarter: "Q2", amount: 95, orders: 9 },
  { region: "华南", quarter: "Q2", amount: 70, orders: 6 },
  { region: "华东", quarter: "Q3", amount: 90, orders: 8 },
  { region: "华东", quarter: "Q3", amount: 55, orders: 4 },
  { region: "华南", quarter: "Q3", amount: 75, orders: 7 },
];

const dashboardCard: GenUISpec = {
  version: 1,
  ui_id: "ui_12345678",
  mode: "interactive",
  title: "季度区域分析",
  spec: {
    root: "dashboard",
    state: { filters: { region: "all", quarter: "all" } },
    elements: {
      dashboard: {
        type: "Stack",
        props: { direction: "vertical", gap: "md" },
        children: ["region_select", "quarter_select", "tabs", "submit_btn"],
      },
      region_select: {
        type: "Select",
        props: {
          label: "地区",
          name: "region",
          options: ["all", "华东", "华南"],
          option_labels: { all: "全部地区" },
          value: { $bindState: "/filters/region" },
        },
      },
      quarter_select: {
        type: "Select",
        props: {
          label: "季度",
          name: "quarter",
          options: ["all", "Q1", "Q2", "Q3", "Q4"],
          option_labels: { all: "全部季度", Q1: "第一季度", Q2: "第二季度", Q3: "第三季度", Q4: "第四季度" },
          value: { $bindState: "/filters/quarter" },
        },
      },
      tabs: {
        type: "Tabs",
        props: {
          tabs: [
            { value: "trend", label: "趋势" },
            { value: "detail", label: "明细" },
          ],
          defaultValue: "trend",
        },
        children: ["metric_chart", "detail_table"],
      },
      metric_chart: {
        type: "Chart",
        props: {
          title: "季度收入与单量",
          chart: "bar",
          x_label: "季度",
          unit: "万元",
          series: ["收入", "单量"],
          rows: [["Q1", 120, 12], ["Q2", 165, 15], ["Q3", 220, 19]],
          sources: [{ id: "demo", title: "合成明细" }],
          dataset: {
            group_by: "quarter",
            group_order: ["Q1", "Q2", "Q3"],
            filters: [
              { field: "region", state_path: "/filters/region" },
              { field: "quarter", state_path: "/filters/quarter" },
            ],
            metrics: [
              { field: "amount", series: "收入", agg: "sum" },
              { field: "orders", series: "单量", agg: "sum" },
            ],
            records: salesRecords,
          },
        },
      },
      detail_table: {
        type: "DataTable",
        props: {
          title: "明细数据",
          columns: ["地区", "季度", "收入", "单量"],
          rows: salesRecords.map((r) => [r.region, r.quarter, r.amount, r.orders]),
          dataset: {
            column_fields: ["region", "quarter", "amount", "orders"],
            filters: [
              { field: "region", state_path: "/filters/region" },
              { field: "quarter", state_path: "/filters/quarter" },
            ],
            records: salesRecords,
          },
        },
      },
      submit_btn: {
        type: "Button",
        props: { label: "深入分析", variant: "primary" },
        on: { press: { action: "submit_action" } },
      },
    },
  },
  submit: {
    action_id: "deep_analyze",
    button_id: "submit_btn",
    label: "深入分析",
    fields: { region: "region_select", quarter: "quarter_select" },
  },
};

it("registers exact 21 backend-allowed components", () => {
  expect([...GENUI_COMPONENT_NAMES].sort()).toEqual([
    "Alert", "Badge", "Button", "Card", "Chart", "Checkbox", "DataTable",
    "Diff", "Grid", "Heading", "Input", "Link", "Radio", "Select",
    "Separator", "Slider", "Stack", "Switch", "Tabs", "Text", "Textarea",
  ]);
});

async function selectAntOption(label: string, optionTitle: string) {
  fireEvent.mouseDown(screen.getByLabelText(label));
  const optionEl = await waitFor(() => {
    const byTitle = document.querySelector(
      `.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option[title="${optionTitle}"]`,
    );
    if (byTitle) return byTitle;
    const match = Array.from(
      document.querySelectorAll(".ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option"),
    ).find((el) => el.textContent?.trim() === optionTitle);
    if (!match) throw new Error(`Option not found: ${optionTitle}`);
    return match;
  });
  fireEvent.click(optionEl);
}

it("filters Chart and DataTable via generic dataset, keeps local exploration enabled in history, and preserves selections after submit", async () => {
  const onSubmit = vi.fn().mockResolvedValue(true);
  const { rerender } = render(
    <GenUIBlock card={dashboardCard} messageId="sales" readOnly={false} busy={false} onSubmit={onSubmit} />,
  );
  expect(await screen.findByText('[["Q1",120,12],["Q2",165,15],["Q3",220,19]]')).toBeTruthy();

  await selectAntOption("地区", "华东");
  expect(await screen.findByText('[["Q1",70,7],["Q2",95,9],["Q3",145,12]]')).toBeTruthy();

  await selectAntOption("季度", "第三季度");
  expect(await screen.findByText('[["Q3",145,12]]')).toBeTruthy();

  // Switch to the DataTable tab and verify synced filtering.
  fireEvent.click(screen.getByRole("tab", { name: "明细" }));
  const table = within(await screen.findByRole("table"));
  expect(table.getAllByRole("row").slice(1).map((row) =>
    within(row).getAllByRole("cell").map((cell) => cell.textContent),
  )).toEqual([["华东", "Q3", "90", "8"], ["华东", "Q3", "55", "4"]]);

  expect(onSubmit).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "深入分析" }));
  await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
  expect(onSubmit).toHaveBeenCalledWith(
    {
      source_assistant_message_id: "sales",
      ui_id: dashboardCard.ui_id,
      action_id: "deep_analyze",
      payload: { region: "华东", quarter: "Q3" },
    },
    "深入分析",
  );

  // Transitioning to readOnly (history) disables ONLY the submit button while preserving user selections & local exploration.
  rerender(<GenUIBlock card={dashboardCard} messageId="sales" readOnly busy={false} onSubmit={onSubmit} />);
  expect((screen.getByRole("button", { name: "深入分析" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("tab", { name: "趋势" }));
  expect(await screen.findByText('[["Q3",145,12]]')).toBeTruthy();
  expect(screen.getByText(/历史消息仅支持本地筛选与切换页签/)).toBeTruthy();
});

it("handles assistantUiSpec, anchor splitting with inline backticks, streaming truncation, and history reconciliation", () => {
  const initialMsg = { id: "sales", role: "assistant", status: "streaming", assistantSteps: [], uiSpecs: [] } as unknown as ChatMessage;
  let state = reducer({ ...INITIAL_CHAT_STATE, conversationId: "test", messages: [initialMsg] }, {
    type: "assistantUiSpec", messageId: "sales", uiSpec: dashboardCard,
  });
  expect(state.messages[0].uiSpecs).toEqual([dashboardCard]);

  // Inline backtick `<!--` must NOT swallow subsequent anchors.
  const anchor = "{{ui:" + dashboardCard.ui_id + "}}";
  const fence = "```";
  const source = `${fence}text\n${anchor}\n${fence}\n\n示例 \`<!--\` 注释\n\n${anchor}\n\n${anchor}`;
  const split = splitGenUI(source, new Map([[dashboardCard.ui_id, dashboardCard]]));
  expect(split.segments.filter((part) => "card" in part)).toHaveLength(1);
  expect(copyGenUI(source, [dashboardCard])).toContain("【可视化界面：季度区域分析】");

  // Streaming mode strips incomplete trailing {{ui:... without hiding already completed inline anchors.
  const live = splitGenUI(`${anchor}\n\n正在输出\n{{ui:ui_abcd`, new Map([[dashboardCard.ui_id, dashboardCard]]), { streaming: true });
  expect(live.segments.filter((part) => "card" in part)).toHaveLength(1);
  expect(live.segments.filter((part) => "text" in part).map((p) => ("text" in p ? p.text : "")).join("")).not.toContain("ui_abcd");

  // Unconfirmed preview reconciliation via historyLoaded.
  const pendingMsg = { ...initialMsg, status: "pending" as const, uiSpecs: [dashboardCard] };
  state = { ...INITIAL_CHAT_STATE, conversationId: "test", messages: [pendingMsg] };
  const history = {
    type: "historyLoaded" as const, conversationId: "test", title: null, projectId: null,
    approval: null, userQuestion: null,
  };
  const syncing = reducer(state, { ...history, messages: [{ ...pendingMsg, uiSpecs: [] }] });
  expect(syncing.messages[0].uiSpecs).toEqual([dashboardCard]);
  expect(syncing.messages[0].errorCode).toBe("network_disconnected");
  const failed = reducer(syncing, { ...history, messages: [{ ...pendingMsg, status: "failed", uiSpecs: [] }] });
  expect(failed.messages[0].uiSpecs).toEqual([]);
  expect(failed.error).toBe("界面卡片预览未保存。");
  const committed = reducer(syncing, { ...history, messages: [{ ...pendingMsg, status: "completed", uiSpecs: [dashboardCard] }] });
  expect(committed.messages[0].uiSpecs).toEqual([dashboardCard]);
  expect(committed.error).toBeNull();
});

it("renders interactive Radio/Slider/Switch controls, toggles conditional Alert via visible, and keeps distinct label IDs across cards", async () => {
  const costCard: GenUISpec = {
    version: 1,
    ui_id: "ui_87654321",
    mode: "interactive",
    title: "云服务部署成本估算器",
    spec: {
      root: "estimator",
      state: { form: { spec: "standard", users: 500, calls: 50, dr: false, support: false } },
      elements: {
        estimator: {
          type: "Stack",
          props: { direction: "vertical", gap: "md" },
          children: ["spec_radio", "users_slider", "calls_slider", "dr_switch", "dr_alert", "support_switch", "quote_btn"],
        },
        spec_radio: {
          type: "Radio",
          props: {
            label: "部署规格",
            name: "spec",
            options: ["lite", "standard", "ha"],
            option_labels: { lite: "轻量版", standard: "标准版", ha: "高可用版" },
            value: { $bindState: "/form/spec" },
          },
        },
        users_slider: {
          type: "Slider",
          props: { label: "并发用户数", min: 100, max: 2000, step: 100, value: { $bindState: "/form/users" } },
        },
        calls_slider: {
          type: "Slider",
          props: { label: "月均调用万次", min: 10, max: 200, step: 10, value: { $bindState: "/form/calls" } },
        },
        dr_switch: {
          type: "Switch",
          props: { label: "是否开启异地灾备", name: "dr", checked: { $bindState: "/form/dr" } },
        },
        dr_alert: {
          type: "Alert",
          props: { title: "异地灾备费用提示", message: "跨区同步将增加约 35% 存储与带宽费用", type: "warning" },
          visible: { $state: "/form/dr", eq: true },
        },
        support_switch: {
          type: "Switch",
          props: { label: "是否包含专属客服", name: "support", checked: { $bindState: "/form/support" } },
        },
        quote_btn: {
          type: "Button",
          props: { label: "生成详细报价方案", variant: "primary" },
          on: { press: { action: "submit_action" } },
        },
      },
    },
    submit: {
      action_id: "generate_quote",
      button_id: "quote_btn",
      label: "生成详细报价方案",
      fields: {
        spec: "spec_radio",
        users: "users_slider",
        calls: "calls_slider",
        dr: "dr_switch",
        support: "support_switch",
      },
    },
  };
  const onSubmit = vi.fn().mockResolvedValue(true);
  render(
    <GenUIBlock card={costCard} messageId="cost-msg" readOnly={false} busy={false} onSubmit={onSubmit} />,
  );

  expect(screen.queryByText("跨区同步将增加约 35% 存储与带宽费用")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "高可用版" }));
  fireEvent.click(screen.getByRole("switch", { name: "是否开启异地灾备" }));
  expect(await screen.findByText("跨区同步将增加约 35% 存储与带宽费用")).toBeTruthy();
  fireEvent.click(screen.getByRole("switch", { name: "是否包含专属客服" }));

  fireEvent.click(screen.getByRole("button", { name: "生成详细报价方案" }));
  await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
  expect(onSubmit).toHaveBeenCalledWith(
    {
      source_assistant_message_id: "cost-msg",
      ui_id: costCard.ui_id,
      action_id: "generate_quote",
      payload: { spec: "ha", users: 500, calls: 50, dr: true, support: true },
    },
    "生成详细报价方案",
  );
});

it("clears the form-level validation banner automatically and assigns unique DOM ids across cards", async () => {
  const formCard: GenUISpec = {
    version: 1,
    ui_id: "ui_23456789",
    mode: "interactive",
    title: "活动策划收集表",
    spec: {
      root: "form",
      state: { form: { topic: "", email: "" } },
      elements: {
        form: {
          type: "Stack",
          props: { direction: "vertical", gap: "md" },
          children: ["topic_input", "email_input", "submit_btn"],
        },
        topic_input: {
          type: "Input",
          props: {
            label: "活动主题",
            name: "topic",
            type: "text",
            value: { $bindState: "/form/topic" },
            validateOn: "change",
            checks: [{ type: "required", message: "请填写活动主题" }],
          },
        },
        email_input: {
          type: "Input",
          props: {
            label: "负责人邮箱",
            name: "email",
            type: "email",
            value: { $bindState: "/form/email" },
            validateOn: "change",
            checks: [
              { type: "required", message: "请填写负责人邮箱" },
              { type: "email", message: "邮箱格式不正确" },
            ],
          },
        },
        submit_btn: {
          type: "Button",
          props: { label: "按表单生成活动方案", variant: "primary" },
          on: { press: { action: "submit_action" } },
        },
      },
    },
    submit: {
      action_id: "create_plan",
      button_id: "submit_btn",
      label: "按表单生成活动方案",
      fields: { topic: "topic_input", email: "email_input" },
    },
  };
  const onSubmit = vi.fn().mockResolvedValue(true);
  render(
    <>
      <GenUIBlock card={formCard} messageId="form-msg-1" readOnly busy={false} onSubmit={onSubmit} />
      <GenUIBlock card={{ ...formCard, ui_id: "ui_34567890" }} messageId="form-msg-2" readOnly={false} busy={false} onSubmit={onSubmit} />
    </>,
  );

  const inputs = screen.getAllByLabelText("活动主题") as HTMLInputElement[];
  expect(inputs).toHaveLength(2);
  expect(inputs[0].id).not.toBe(inputs[1].id);

  const buttons = screen.getAllByRole("button", { name: "按表单生成活动方案" });
  expect((buttons[0] as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(buttons[1]);
  expect(await screen.findByText("请检查表单字段。")).toBeTruthy();
  expect(onSubmit).not.toHaveBeenCalled();

  const emailInputs = screen.getAllByLabelText("负责人邮箱") as HTMLInputElement[];
  fireEvent.change(inputs[1], { target: { value: "新品发布会" } });
  fireEvent.change(emailInputs[1], { target: { value: "not-an-email" } });
  expect(screen.getByText("请检查表单字段。")).toBeTruthy();

  fireEvent.change(emailInputs[1], { target: { value: "owner@example.com" } });
  await waitFor(() => expect(screen.queryByText("请检查表单字段。")).toBeNull());

  fireEvent.click(buttons[1]);
  await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
  expect(onSubmit).toHaveBeenCalledWith(
    {
      source_assistant_message_id: "form-msg-2",
      ui_id: "ui_34567890",
      action_id: "create_plan",
      payload: { topic: "新品发布会", email: "owner@example.com" },
    },
    "按表单生成活动方案",
  );
});

it("matches Python dataset fixture parity across scalars, rounding, and ordering", () => {
  const fixturePath = path.resolve(process.cwd(), "../tests/fixtures/genui_dataset_cases.json");
  const fixture = JSON.parse(fs.readFileSync(fixturePath, "utf-8"));
  for (const c of fixture.chart_cases) {
    expect(computeChartRows(c, (pointer: string) => pointer.split("/").slice(1).reduce<unknown>((acc, seg) => (acc as Record<string, unknown>)?.[seg], c.state))).toEqual(c.expected);
  }
  for (const c of fixture.table_cases) {
    expect(computeTableRows(c, (pointer: string) => pointer.split("/").slice(1).reduce<unknown>((acc, seg) => (acc as Record<string, unknown>)?.[seg], c.state))).toEqual(c.expected);
  }
});

it("degrades safely on runtime node budget overflow, keeps retry clickable when blocked, supports unbound controls and slider aria", () => {
  const overflowCard: GenUISpec = {
    version: 1,
    ui_id: "ui_overflow1",
    mode: "display",
    title: "Oversized Repeat",
    spec: {
      root: "list",
      state: { rows: Array.from({ length: 120 }, (_, i) => i) },
      elements: {
        list: { type: "Stack", props: {}, repeat: { statePath: "/rows" }, children: ["a", "b"] },
        a: { type: "Text", props: { text: "row" } },
        b: { type: "Badge", props: { text: "badge" } },
      },
    },
  };
  render(<GenUIBlock card={overflowCard} messageId="m-over" readOnly busy={false} />);
  expect(screen.getByText("该可视化界面内容超出显示上限。")).toBeTruthy();

  const onSubmit = vi.fn().mockResolvedValue(true);
  const retryAction = {
    source_assistant_message_id: "sales",
    ui_id: dashboardCard.ui_id,
    action_id: "deep_analyze",
    payload: { region: "all", quarter: "all" },
  };
  render(
    <GenUIBlock
      card={dashboardCard}
      messageId="sales"
      readOnly={false}
      busy
      retryDisabled={false}
      pendingRetry={retryAction}
      onSubmit={onSubmit}
    />,
  );
  const retryBtn = screen.getByRole("button", { name: "重试提交" }) as HTMLButtonElement;
  expect(retryBtn.disabled).toBe(false);
  fireEvent.click(retryBtn);
  expect(onSubmit).toHaveBeenCalledWith(retryAction, "深入分析");

  const unboundCard: GenUISpec = {
    version: 1,
    ui_id: "ui_unbound1",
    mode: "interactive",
    title: "Unbound Controls",
    spec: {
      root: "box",
      elements: {
        box: { type: "Stack", props: {}, children: ["inp", "chk", "rad", "sld"] },
        inp: { type: "Input", props: { name: "note", label: "本地备注", value: "初始备注" } },
        chk: { type: "Checkbox", props: { name: "agree", label: "本地勾选", checked: true } },
        rad: { type: "Radio", props: { name: "mode", label: "模式", options: ["fast", "deep"], value: "deep" } },
        sld: { type: "Slider", props: { label: "阈值", min: 0, max: 10, step: 1, value: 7 } },
      },
    },
  };
  render(<GenUIBlock card={unboundCard} messageId="m-unbound" readOnly busy={false} />);
  const inp = screen.getByLabelText("本地备注") as HTMLInputElement;
  expect(inp.value).toBe("初始备注");
  fireEvent.change(inp, { target: { value: "更新备注" } });
  expect(inp.value).toBe("更新备注");
  const chk = screen.getByLabelText("本地勾选") as HTMLInputElement;
  expect(chk.checked).toBe(true);
  fireEvent.click(chk);
  expect(chk.checked).toBe(false);
  expect((screen.getByRole("radio", { name: "deep" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByRole("slider").getAttribute("aria-labelledby")).toBeTruthy();

  // Shared cardStoresRef preserves local selection when remounted across container moves.
  const storeMap = new Map<string, ReturnType<typeof createBoundedCardStore>>();
  const storeRef = { current: storeMap };
  const firstRender = render(
    <div>
      <GenUIBlock card={dashboardCard} messageId="m-move" readOnly={false} busy={false} cardStoresRef={storeRef} />
    </div>,
  );
  expect(storeMap.get(dashboardCard.ui_id)?.get("/filters/region")).toBe("all");
  storeMap.get(dashboardCard.ui_id)?.set("/filters/region", "华东");
  firstRender.unmount();
  render(
    <section>
      <GenUIBlock card={dashboardCard} messageId="m-move" readOnly busy={false} cardStoresRef={storeRef} />
    </section>,
  );
  expect(storeMap.get(dashboardCard.ui_id)?.get("/filters/region")).toBe("华东");
});

it("rejects additions beyond the static push budget without losing the last valid state", () => {
  const items = Array.from({ length: 20 }, (_, i) => i);
  const store = createBoundedCardStore({ local: { items } });
  store.set("/local/items", [...items, 20]);
  store.update({ "/local/items": [...items, 20] });
  expect(store.get("/local/items")).toEqual(items);
  store.set("/local/items", items.slice(1));
  expect(store.get("/local/items")).toEqual(items.slice(1));
});

it("computes all 60 monthly prices locally across live control changes", () => {
  const fixture = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), "../tests/fixtures/genui_pricing.json"), "utf8"));
  const { title, ...spec } = fixture;
  const card: GenUISpec = { version: 1, ui_id: "ui_12345678", mode: "interactive", title, spec };
  const submit = vi.fn();
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Unexpected fetch"));
  const xhr = vi.spyOn(XMLHttpRequest.prototype, "send").mockImplementation(() => {});
  try {
    render(<GenUIBlock card={card} messageId="pricing" readOnly={false} busy={false} onSubmit={submit} />);
    const slider = screen.getByRole("slider");
    const backup = screen.getByRole("switch");
    for (const [plan, price] of Object.entries({ basic: 100, pro: 200, enterprise: 500 })) {
      fireEvent.click(screen.getByRole("radio", { name: plan }));
      for (const enabled of [false, true]) {
        if (backup.getAttribute("aria-checked") !== String(enabled)) fireEvent.click(backup);
        expect(Boolean(screen.queryByText("每台每月加收20元"))).toBe(enabled);
        fireEvent.keyDown(slider, { key: "Home", keyCode: 36 });
        for (let count = 1; count <= 10; count++) {
          if (count > 1) fireEvent.keyDown(slider, { key: "ArrowRight", keyCode: 39 });
          expect(screen.getByText(`月费 ${count * (price + (enabled ? 20 : 0))} 元`)).toBeTruthy();
        }
      }
    }
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(xhr).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
  } finally {
    fetchSpy.mockRestore();
    xhr.mockRestore();
  }
});
