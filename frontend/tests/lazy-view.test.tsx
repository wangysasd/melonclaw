import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { lazyView } from "../src/components/lazyView";

it("retries a failed module without resetting the surrounding workspace", async () => {
  const load = vi.fn().mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ default: () => <p>模块已加载</p> });
  const Page = lazyView("拓展", load);
  render(<><input aria-label="草稿" /><Page /></>);
  fireEvent.change(screen.getByLabelText("草稿"), { target: { value: "保留" } });
  fireEvent.click(await screen.findByText("重试加载"));
  await screen.findByText("模块已加载");
  expect(screen.getByDisplayValue("保留")).toBeTruthy();
  expect(load).toHaveBeenCalledTimes(2);
});
