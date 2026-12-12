import { createContext, useContext, useMemo, type ReactNode } from "react";

export type ResultScope = { userId: string; conversationId: string; projectId: string | null; messageId?: string };
const Context = createContext<ResultScope | null>(null);
export function ResultProvider({ userId, conversationId, projectId, messageId, children }: ResultScope & { children: ReactNode }) {
  const value = useMemo(() => ({ userId, conversationId, projectId, messageId }), [userId, conversationId, projectId, messageId]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
export function useResultScope() { return useContext(Context); }
