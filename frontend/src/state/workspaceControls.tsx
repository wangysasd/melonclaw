import { createContext, useContext, useMemo, type ReactNode } from "react";

const controls = () => ({ openSidebar: () => {}, dirty: false });
const Context = createContext(controls());
export function WorkspaceControls({ children }: { children: ReactNode }) {
  const value = useMemo(controls, []);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
export const useWorkspaceControls = () => useContext(Context);
