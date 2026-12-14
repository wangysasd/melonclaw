import { INITIAL_STATE, reducer, type SessionAction, type SessionState } from "./sessionState";

const scopes = {
  identity: ["userId"],
  conversation: ["userId", "epoch", "conversationId"],
  shell: ["userId", "contextReady", "status"],
  directory: ["userId", "status", "modelOptions", "skills", "skillsLoading", "skillsError"],
  workspace: ["userId", "status", "contextReady", "projects", "projectId", "conversationId",
    "conversations", "optimisticConversations", "conversationCursor", "conversationsLoading",
    "conversationsLoadFailed", "recents", "recentsCursor", "conversationListRevision", "runningConversationIds"],
  all: Object.keys(INITIAL_STATE) as (keyof SessionState)[],
} as const;
export type Scope = keyof typeof scopes;
export type Slice<S extends Scope> = Pick<SessionState, typeof scopes[S][number]>;

export function createSessionStore(userId: string) {
  const stateRef = { current: { ...INITIAL_STATE, userId } };
  const listeners = new Set<() => void>();
  const snapshots = new Map<Scope, SessionState>();
  function snapshot<S extends Scope>(scope: S): Slice<S> {
    const last = snapshots.get(scope);
    const current = stateRef.current;
    if (last && scopes[scope].every(key => Object.is(last[key], current[key]))) return last;
    snapshots.set(scope, current);
    return current;
  }
  return {
    stateRef, snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    dispatch(action: SessionAction) {
      const next = reducer(stateRef.current, action);
      if (next === stateRef.current) return;
      stateRef.current = next;
      listeners.forEach(listener => listener());
    },
  };
}
