import type { AssistantStep } from "../types/api";
import type { GenUISpec } from "./types";

const GENUI_TOOL = "render_ui";
const ANCHOR = /^ {0,3}\{\{ui:(ui_[a-f0-9]{8})\}\}[ \t]*$/;
const TRAILING_PARTIAL_ANCHOR = /(^|\n) {0,3}\{\{ui:[^\n}]*\}?$/;

export function getGenUICards(steps: AssistantStep[], uiSpecs?: GenUISpec[]) {
  const cards = new Map<string, GenUISpec>();
  for (const spec of uiSpecs ?? []) {
    if (spec?.ui_id) cards.set(spec.ui_id, spec);
  }
  const pending = new Map<string, string>();
  for (const step of [...steps].sort((a, b) => a.ordinal - b.ordinal)) {
    for (const call of [...step.tool_calls].sort((a, b) => a.batch_index - b.batch_index)) {
      if (call.name !== GENUI_TOOL) continue;
      if (call.status === "running" || call.status === "queued") {
        pending.set(call.call_id, call.ui_title ?? "可视化界面");
      }
    }
  }
  return { cards, pending };
}

function stripInlineCode(line: string): string {
  return line.replace(/`+[^`]*`+/g, "");
}

export function splitGenUI(
  source: string,
  cards: Map<string, GenUISpec>,
  options?: { streaming?: boolean },
) {
  const effectiveSource = options?.streaming
    ? source.replace(TRAILING_PARTIAL_ANCHOR, "$1")
    : source;
  const segments: ({ text: string } | { card: GenUISpec })[] = [];
  const remaining = new Map(cards);
  if (!cards.size) return { segments: [{ text: effectiveSource }], remaining };
  let text = "";
  let fence: RegExp | undefined;
  let comment = false;
  for (const line of effectiveSource.split(/(?<=\n)/)) {
    const body = line.replace(/\r?\n$/, "");
    if (comment) {
      if (stripInlineCode(body).includes("-->")) comment = false;
    } else if (fence) {
      if (fence.test(body)) fence = undefined;
    } else {
      const marker = /^ {0,3}(\x60{3,}|~{3,}|\$\$)(.*)$/.exec(body);
      if (marker) {
        if (marker[1] !== "$$" || !marker[2].includes("$$")) {
          const close = marker[1] === "$$" ? "\\$\\$" : marker[1][0] + "{" + marker[1].length + ",}";
          fence = new RegExp("^ {0,3}" + close + "\\s*$");
        }
      } else {
        const plain = stripInlineCode(body);
        if (plain.includes("<!--") && !plain.includes("-->")) {
          comment = true;
        } else {
          const id = ANCHOR.exec(body)?.[1];
          if (id && cards.has(id)) {
            const card = remaining.get(id);
            if (card) {
              if (text) segments.push({ text });
              segments.push({ card });
              text = "";
              remaining.delete(id);
            }
            continue;
          }
        }
      }
    }
    text += line;
  }
  if (text) segments.push({ text });
  return { segments, remaining };
}

export function copyGenUI(source: string, uiSpecs?: GenUISpec[]) {
  const cards = new Map<string, GenUISpec>();
  for (const spec of uiSpecs ?? []) {
    if (spec?.ui_id) cards.set(spec.ui_id, spec);
  }
  return splitGenUI(source, cards).segments.map((part) =>
    "text" in part ? part.text : "【可视化界面：" + part.card.title + "】\n",
  ).join("");
}
