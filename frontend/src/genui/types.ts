import type { Spec } from "@json-render/core";

export interface UIAction {
  source_assistant_message_id: string;
  ui_id: string;
  action_id: string;
  payload: Record<string, string | number | boolean>;
}

export interface GenUISubmitSpec {
  action_id: string;
  button_id: string;
  label?: string;
  fields: Record<string, string>;
}

export interface GenUISpec {
  version: 1;
  ui_id: string;
  title: string;
  mode: "display" | "interactive";
  spec: Spec;
  submit?: GenUISubmitSpec;
}

export type SubmitUIAction = (action: UIAction, label?: string) => Promise<boolean>;
