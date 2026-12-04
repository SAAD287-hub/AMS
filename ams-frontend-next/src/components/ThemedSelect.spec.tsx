// Regression tests for audit finding H-13: the custom select could not be
// operated from the keyboard and exposed no combobox/listbox semantics.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ThemedSelect, type ThemedSelectOption } from "./ThemedSelect";

const OPTIONS: ThemedSelectOption[] = [
  { value: "a", label: "Alpha" },
  { value: "b", label: "Bravo", disabled: true },
  { value: "c", label: "Charlie", meta: "CH-1" },
  { value: "d", label: "Delta" },
];

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

function render(value: string, onChange = vi.fn(), extra: { disabled?: boolean } = {}) {
  act(() => {
    root.render(<ThemedSelect value={value} options={OPTIONS} onChange={onChange} ariaLabel="Unit" {...extra} />);
  });
  return onChange;
}

function combobox() {
  return host.querySelector('[role="combobox"]') as HTMLInputElement;
}

function press(key: string) {
  act(() => {
    combobox().dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

function activeOption() {
  const id = combobox().getAttribute("aria-activedescendant");
  return id ? document.getElementById(id) : null;
}

it("exposes combobox semantics on the focusable input", () => {
  render("");
  const input = combobox();

  expect(input).not.toBeNull();
  expect(input.getAttribute("aria-label")).toBe("Unit");
  expect(input.getAttribute("aria-expanded")).toBe("false");
  expect(input.getAttribute("aria-autocomplete")).toBe("list");
  expect(host.querySelector(".assignment-trigger")?.getAttribute("aria-label")).toBeNull();
});

it("opens with ArrowDown and marks the listbox and options", () => {
  render("");
  press("ArrowDown");

  expect(combobox().getAttribute("aria-expanded")).toBe("true");
  const listbox = document.getElementById(combobox().getAttribute("aria-controls") ?? "");
  expect(listbox?.getAttribute("role")).toBe("listbox");
  const options = Array.from(document.querySelectorAll('[role="option"]'));
  expect(options.map(option => option.textContent)).toEqual(["Alpha", "Bravo", "CharlieCH-1", "Delta"]);
  expect(options[1].getAttribute("aria-disabled")).toBe("true");
  expect(activeOption()?.textContent).toBe("Alpha");
});

it("moves with the arrow keys, skips disabled options and selects with Enter", () => {
  const onChange = render("");
  press("ArrowDown");
  press("ArrowDown");

  expect(activeOption()?.textContent).toBe("CharlieCH-1");
  press("Enter");

  expect(onChange).toHaveBeenCalledWith("c");
  expect(combobox().getAttribute("aria-expanded")).toBe("false");
});

it("supports ArrowUp, Home and End", () => {
  render("");
  press("ArrowDown");
  press("End");
  expect(activeOption()?.textContent).toBe("Delta");
  press("ArrowUp");
  expect(activeOption()?.textContent).toBe("CharlieCH-1");
  press("Home");
  expect(activeOption()?.textContent).toBe("Alpha");
});

it("starts on the current value and marks it selected", () => {
  render("d");
  press("ArrowDown");

  expect(activeOption()?.textContent).toBe("Delta");
  expect(activeOption()?.getAttribute("aria-selected")).toBe("true");
});

it("filters by typing and Enter picks the first match", () => {
  const onChange = render("");
  const input = combobox();
  act(() => {
    input.focus();
  });
  act(() => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setter.call(input, "del");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });

  expect(activeOption()?.textContent).toBe("Delta");
  press("Enter");
  expect(onChange).toHaveBeenCalledWith("d");
});

it("closes with Escape without changing the value", () => {
  const onChange = render("a");
  press("ArrowDown");
  press("ArrowDown");
  press("Escape");

  expect(combobox().getAttribute("aria-expanded")).toBe("false");
  expect(onChange).not.toHaveBeenCalled();
});

it("still selects with the mouse", () => {
  const onChange = render("");
  press("ArrowDown");
  const delta = Array.from(document.querySelectorAll('[role="option"]')).find(option => option.textContent === "Delta");
  act(() => {
    (delta as HTMLElement).click();
  });

  expect(onChange).toHaveBeenCalledWith("d");
});

it("does nothing when disabled", () => {
  const onChange = render("", vi.fn(), { disabled: true });
  press("ArrowDown");

  expect(combobox().getAttribute("aria-expanded")).toBe("false");
  expect(onChange).not.toHaveBeenCalled();
});
