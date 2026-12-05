import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { installDialogFocusManager } from "./dialogFocus";

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

function tab(shiftKey = false) {
  const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true });
  document.activeElement?.dispatchEvent(event);
  return event;
}

function openDialog(html: string) {
  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  dialog.setAttribute("aria-modal", "true");
  dialog.innerHTML = html;
  document.body.appendChild(dialog);
  return dialog;
}

describe("modal focus handling (audit L-17)", () => {
  let uninstall: () => void;
  let trigger: HTMLButtonElement;

  beforeEach(() => {
    document.body.innerHTML = "";
    trigger = document.createElement("button");
    trigger.textContent = "Open";
    document.body.appendChild(trigger);
    trigger.focus();
    uninstall = installDialogFocusManager(document);
  });

  afterEach(() => uninstall());

  it("moves focus into a modal when it opens", async () => {
    openDialog('<input id="first"><button id="save">Save</button>');
    await flush();
    expect(document.activeElement?.id).toBe("first");
  });

  it("leaves focus alone when the modal already focused a control (autoFocus)", async () => {
    const dialog = openDialog('<input id="first"><input id="auto">');
    (dialog.querySelector("#auto") as HTMLInputElement).focus();
    await flush();
    expect(document.activeElement?.id).toBe("auto");
  });

  it("keeps Tab and Shift+Tab inside the modal", async () => {
    openDialog('<input id="first"><button id="last">Save</button>');
    await flush();
    (document.getElementById("last") as HTMLButtonElement).focus();
    expect(tab().defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe("first");
    expect(tab(true).defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe("last");
  });

  it("does not move Tab between controls in the middle", async () => {
    openDialog('<input id="first"><input id="middle"><button id="last">Save</button>');
    await flush();
    expect(tab().defaultPrevented).toBe(false);
  });

  it("returns focus to the trigger when the modal closes", async () => {
    const dialog = openDialog('<input id="first">');
    await flush();
    expect(document.activeElement?.id).toBe("first");
    dialog.remove();
    await flush();
    expect(document.activeElement).toBe(trigger);
  });

  it("ignores dialogs that are not modal or are hidden", async () => {
    const panel = document.createElement("div");
    panel.setAttribute("role", "dialog");
    panel.innerHTML = '<input id="panel-input">';
    document.body.appendChild(panel);
    openDialog('<input id="hidden-input">').hidden = true;
    await flush();
    expect(document.activeElement).toBe(trigger);
  });
});
