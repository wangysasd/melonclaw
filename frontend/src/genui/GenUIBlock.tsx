import { Component, lazy, Suspense, useEffect, useMemo, useRef, useState, type MutableRefObject, type ReactNode } from "react";
import { JSONUIProvider, Renderer, useActions, useStateStore, useValidation } from "@json-render/react";
import { createStateStore, resolvePropValue, type DirectiveDefinition, type StateStore } from "@json-render/core";
import { standardDirectives } from "@json-render/directives";
import { calculationDirectives } from "./calculations";
import { Button } from "antd";
import { FormBusyContext, registry } from "./registry";
import type { GenUISpec, SubmitUIAction, UIAction } from "./types";
import "./genui.css";

const FORM_VALIDATION_ERROR = "请检查表单字段。";
const MAX_RUNTIME_RENDERED_NODES = 200;
const MAX_PUSH_ITEMS = 20;
const MAX_DIRECTIVE_STRING_LEN = 10_000;

// Check dynamic output before allocating the joined string, including after a local edit.
const boundedDirectives: DirectiveDefinition[] = [...standardDirectives, ...calculationDirectives].map((directive: DirectiveDefinition) => ({
  ...directive,
  resolve(value: unknown, ctx) {
    const raw = value as Record<string, unknown>;
    let result: unknown;
    if (directive.name === "$join" || directive.name === "$concat") {
      const concat = directive.name === "$concat";
      const input = concat ? raw.$concat : resolvePropValue(raw.$join, ctx);
      const separator = concat ? "" : String(raw.separator ?? ", ");
      const parts: string[] = [];
      let length = 0;
      for (const item of Array.isArray(input) ? input : [input]) {
        const part = String((concat ? resolvePropValue(item, ctx) : item) ?? "");
        length += [...part].length + (parts.length ? [...separator].length : 0);
        if (length > MAX_DIRECTIVE_STRING_LEN) throw new RangeError("表达式输出过长");
        parts.push(part);
      }
      result = parts.join(separator);
    } else {
      result = directive.resolve(value, ctx);
    }
    if (typeof result === "string" && [...result].length > MAX_DIRECTIVE_STRING_LEN) {
      throw new RangeError("表达式输出过长");
    }
    return result;
  },
}));

function readStatePointer(state: Record<string, unknown>, pointer: string): unknown {
  if (!pointer.startsWith("/")) return undefined;
  let current: unknown = state;
  for (const segment of pointer.slice(1).split("/")) {
    const key = segment.replace(/~1/g, "/").replace(/~0/g, "~");
    if (Array.isArray(current) && /^\d+$/.test(key)) {
      current = current[Number(key)];
    } else if (current && typeof current === "object" && Object.prototype.hasOwnProperty.call(current, key)) {
      current = (current as Record<string, unknown>)[key];
    } else {
      return undefined;
    }
  }
  return current;
}

function exceedsRenderedBudget(spec: GenUISpec["spec"], state: Record<string, unknown>): boolean {
  let count = 0;
  const active = new Set<string>();
  const walk = (id: string): boolean => {
    if (active.has(id)) return true;
    const el = spec.elements[id];
    if (!el) return false;
    count += 1;
    if (count > MAX_RUNTIME_RENDERED_NODES) return true;
    active.add(id);
    const children = el.children ?? [];
    const repeatPath = el.repeat && typeof el.repeat.statePath === "string" ? el.repeat.statePath : null;
    if (repeatPath) {
      const items = readStatePointer(state, repeatPath);
      const copies = Array.isArray(items) ? items.length : 0;
      for (let i = 0; i < copies; i += 1) {
        for (const childId of children) {
          if (walk(childId)) return true;
        }
      }
    } else {
      for (const childId of children) {
        if (walk(childId)) return true;
      }
    }
    active.delete(id);
    return false;
  };
  return walk(spec.root);
}

const Devtools = import.meta.env.DEV && import.meta.env.VITE_GENUI_DEVTOOLS === "1"
  ? lazy(() => import("@json-render/devtools-react").then((module) => ({ default: module.JsonRenderDevtools })))
  : null;

interface BlockProps {
  card: GenUISpec;
  messageId: string;
  readOnly: boolean;
  busy: boolean;
  retryDisabled?: boolean;
  cardStoresRef?: MutableRefObject<Map<string, StateStore>>;
  onSubmit?: SubmitUIAction;
  pendingRetry?: UIAction;
}

class GenUIErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <p role="status" className="result-muted">该可视化界面暂时无法显示。</p> : this.props.children;
  }
}

function InteractiveRenderer({ card, messageId, readOnly, busy, retryDisabled, onSubmit, pendingRetry }: BlockProps) {
  const store = useStateStore();
  const snapshot = store.getSnapshot();
  const budgetExceeded = useMemo(() => exceedsRenderedBudget(card.spec, snapshot), [card.spec, snapshot]);
  const validation = useValidation();
  const { registerHandler } = useActions();
  const inFlight = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const hasFieldErrors = Object.values(validation.fieldStates).some((state) => state.result?.valid === false);

  useEffect(() => {
    if (error === FORM_VALIDATION_ERROR && !hasFieldErrors) setError("");
  }, [error, hasFieldErrors]);

  const submitLocked = readOnly || busy || pending || Boolean(pendingRetry);

  const renderSpec = useMemo(() => {
    const buttonId = card.submit?.button_id;
    if (!submitLocked || !buttonId || !card.spec.elements[buttonId]) return card.spec;
    const button = card.spec.elements[buttonId];
    return {
      ...card.spec,
      elements: {
        ...card.spec.elements,
        [buttonId]: {
          ...button,
          props: {
            ...button.props,
            disabled: true,
          },
        },
      },
    };
  }, [card.spec, card.submit?.button_id, submitLocked]);

  async function submit(action: UIAction) {
    if (!onSubmit || inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    setError("");
    try {
      const confirmed = await onSubmit(action, card.submit?.label);
      if (!confirmed) setError("提交结果尚未确认，可以重试同一请求。");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "提交失败，请稍后再试。");
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  async function handleSubmit() {
    if (submitLocked || inFlight.current || !onSubmit || !card.submit) return;
    if (!validation.validateAll()) {
      setError(FORM_VALIDATION_ERROR);
      return;
    }
    const payload: UIAction["payload"] = {};
    for (const [name, id] of Object.entries(card.submit.fields)) {
      const props = card.spec.elements[id]?.props ?? {};
      const binding = props.value ?? props.checked;
      const path = binding && typeof binding === "object" && "$bindState" in binding ? binding.$bindState : null;
      const value = typeof path === "string" ? store.get(path) : null;
      if (typeof value !== "string" && typeof value !== "boolean" && (typeof value !== "number" || !Number.isFinite(value))) {
        setError("请填完表单再提交。");
        return;
      }
      payload[name] = value;
    }
    await submit({
      source_assistant_message_id: messageId,
      ui_id: card.ui_id,
      action_id: card.submit.action_id,
      payload,
    });
  }

  const handlerRef = useRef(handleSubmit);
  handlerRef.current = handleSubmit;
  useEffect(() => {
    registerHandler("submit_action", () => handlerRef.current());
  }, [registerHandler]);

  return (
    <FormBusyContext.Provider value={pending}>
      {budgetExceeded ? (
        <p role="status" className="result-muted">该可视化界面内容超出显示上限。</p>
      ) : (
        <div className="mc-genui-form">
          <Renderer spec={renderSpec} registry={registry} />
        </div>
      )}
      {(error || pendingRetry) && (
        <p className="mc-genui-status" role="status">
          {error || "提交结果尚未确认，可以重试同一请求。"}
        </p>
      )}
      {pendingRetry && (
        <Button
          size="small"
          disabled={Boolean(retryDisabled) || pending}
          onClick={() => void submit(pendingRetry)}
        >
          重试提交
        </Button>
      )}
      {card.submit && readOnly && !pendingRetry && (
        <p className="mc-genui-hint">历史消息仅支持本地筛选与切换页签；最新回复可提交表单。</p>
      )}
    </FormBusyContext.Provider>
  );
}

export function createBoundedCardStore(initialState: GenUISpec["spec"]["state"]): StateStore {
  const local = createStateStore(initialState);
  const acceptable = (path: string, value: unknown) => {
    if (typeof value === "string") return [...value].length <= MAX_DIRECTIVE_STRING_LEN;
    if (!Array.isArray(value)) return true;
    const previous = local.get(path);
    // Existing larger read-only arrays can still shrink through removeState.
    return value.length <= MAX_PUSH_ITEMS || (Array.isArray(previous) && value.length < previous.length);
  };
  return {
    ...local,
    set: (path: string, value: unknown) => {
      if (acceptable(path, value)) local.set(path, value);
    },
    update: (values: Record<string, unknown>) =>
      local.update(Object.fromEntries(Object.entries(values).filter(([path, value]) => acceptable(path, value)))),
  };
}

function useCardStore(
  uiId: string,
  initialState: GenUISpec["spec"]["state"],
  cardStoresRef?: MutableRefObject<Map<string, StateStore>>,
): StateStore {
  const [store] = useState(() => {
    const existing = cardStoresRef?.current.get(uiId);
    if (existing) return existing;
    const created = createBoundedCardStore(initialState);
    cardStoresRef?.current.set(uiId, created);
    return created;
  });
  return store;
}

function DisplayRenderer({ card }: { card: GenUISpec }) {
  const store = useStateStore();
  const snapshot = store.getSnapshot();
  const budgetExceeded = useMemo(() => exceedsRenderedBudget(card.spec, snapshot), [card.spec, snapshot]);
  if (budgetExceeded) {
    return <p role="status" className="result-muted">该可视化界面内容超出显示上限。</p>;
  }
  return <Renderer spec={card.spec} registry={registry} />;
}

function CardContent(props: BlockProps) {
  const { card } = props;
  const store = useCardStore(card.ui_id, card.spec.state, props.cardStoresRef);
  return (
    <JSONUIProvider registry={registry} store={store} directives={boundedDirectives}>
      {card.mode === "interactive"
        ? <InteractiveRenderer {...props} />
        : <DisplayRenderer card={card} />}
      {Devtools && !props.readOnly && (
        <Suspense fallback={null}>
          <Devtools spec={card.spec} reserveSpace={false} />
        </Suspense>
      )}
    </JSONUIProvider>
  );
}

export default function GenUIBlock(props: BlockProps) {
  const { card } = props;
  if (card.version !== 1) return <p role="status">该可视化界面版本暂不支持。</p>;
  return (
    <GenUIErrorBoundary>
      <div className="mc-genui-scope" aria-label={card.title}>
        <CardContent {...props} />
      </div>
    </GenUIErrorBoundary>
  );
}
