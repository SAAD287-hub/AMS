import { describe, expect, it, vi } from "vitest";

import { createSubmitGuard } from "./submitGuard";

describe("createSubmitGuard (audit M-19)", () => {
  it("ignores a second submit while the first is in flight", async () => {
    const busy: boolean[] = [];
    const run = createSubmitGuard(value => busy.push(value));
    let release!: () => void;
    const post = vi.fn(() => new Promise<void>(resolve => { release = resolve; }));

    const first = run(post);
    const second = await run(post); // double click

    expect(second).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
    release();
    expect(await first).toBe(true);
    expect(busy).toEqual([true, false]);
  });

  it("allows the next submit after a failure", async () => {
    const run = createSubmitGuard(() => {});

    await expect(run(() => Promise.reject(new Error("400")))).rejects.toThrow("400");
    const retry = vi.fn(() => Promise.resolve());
    expect(await run(retry)).toBe(true);
    expect(retry).toHaveBeenCalledTimes(1);
  });
});
