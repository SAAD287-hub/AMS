"use client";

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { DropdownPortal } from "@/components/DropdownPortal";

export interface ThemedSelectOption {
  value: string;
  label: string;
  meta?: string;
  disabled?: boolean;
}

function SelectIcon({ open }: { open: boolean }) {
  return (
    <svg width={13} height={13} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={open ? "M18 15l-6-6-6 6" : "M6 9l6 6 6-6"} />
    </svg>
  );
}

function firstEnabled(options: ThemedSelectOption[], from: number, step: 1 | -1): number {
  for (let index = from; index >= 0 && index < options.length; index += step) {
    if (!options[index].disabled) return index;
  }
  return -1;
}

/**
 * Searchable select following the WAI-ARIA combobox pattern (audit H-13):
 * the input is the combobox, the menu is a listbox and the highlighted option
 * is announced through aria-activedescendant, so focus never has to leave the
 * input. ArrowUp/ArrowDown/Home/End move, Enter picks, Escape and Tab close.
 */
export function ThemedSelect({
  value,
  options,
  onChange,
  placeholder = "Select option",
  ariaLabel,
  disabled = false,
  size = "default",
}: {
  value: string;
  options: ThemedSelectOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  size?: "default" | "compact";
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(-1);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const baseId = useId();
  const listboxId = `${baseId}-listbox`;
  const optionId = (index: number) => `${baseId}-option-${index}`;
  const selected = options.find(option => option.value === value) ?? null;
  const normalizedQuery = query.trim().toLowerCase();
  const filteredOptions = useMemo(() => {
    if (!normalizedQuery) return options;
    return options.filter(option => `${option.label} ${option.meta ?? ""}`.toLowerCase().includes(normalizedQuery));
  }, [normalizedQuery, options]);

  const close = () => {
    setOpen(false);
    setQuery("");
    setActiveIndex(-1);
  };

  const focusInput = () => requestAnimationFrame(() => inputRef.current?.focus());
  const openMenu = () => {
    if (disabled) return;
    setOpen(true);
    focusInput();
  };

  const choose = (option: ThemedSelectOption | undefined) => {
    if (!option || option.disabled) return;
    onChange(option.value);
    close();
  };

  useEffect(() => {
    setQuery("");
    setOpen(false);
    setActiveIndex(-1);
  }, [value]);

  // Whenever the visible list changes, start on the current value if it is
  // shown, otherwise on the first option that can be picked.
  useEffect(() => {
    if (!open) return;
    const currentIndex = filteredOptions.findIndex(option => option.value === value && !option.disabled);
    setActiveIndex(currentIndex >= 0 ? currentIndex : firstEnabled(filteredOptions, 0, 1));
  }, [open, filteredOptions, value]);

  useEffect(() => {
    if (!open || activeIndex < 0) return;
    const element = document.getElementById(optionId(activeIndex));
    element?.scrollIntoView?.({ block: "nearest" });
  }, [open, activeIndex, baseId]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      close();
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  const move = (step: 1 | -1) => {
    if (!filteredOptions.length) return;
    const start = activeIndex < 0 ? (step === 1 ? 0 : filteredOptions.length - 1) : activeIndex + step;
    const next = firstEnabled(filteredOptions, start, step);
    if (next >= 0) setActiveIndex(next);
  };

  const onInputKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (disabled) return;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        if (!open) {
          setOpen(true);
        } else {
          move(1);
        }
        break;
      case "ArrowUp":
        event.preventDefault();
        if (!open) {
          setOpen(true);
        } else {
          move(-1);
        }
        break;
      case "Home":
        if (!open) return;
        event.preventDefault();
        setActiveIndex(firstEnabled(filteredOptions, 0, 1));
        break;
      case "End":
        if (!open) return;
        event.preventDefault();
        setActiveIndex(firstEnabled(filteredOptions, filteredOptions.length - 1, -1));
        break;
      case "Enter":
        if (!open) return;
        // Keep Enter from submitting the surrounding form while choosing.
        event.preventDefault();
        choose(filteredOptions[activeIndex]);
        break;
      case "Escape":
        if (!open) return;
        // Close only the menu, not a dialog that also listens for Escape.
        event.preventDefault();
        event.stopPropagation();
        close();
        break;
      case "Tab":
        if (open) close();
        break;
      default:
        break;
    }
  };

  const activeOptionId = open && activeIndex >= 0 && activeIndex < filteredOptions.length ? optionId(activeIndex) : undefined;

  return (
    <div
      ref={rootRef}
      className={`assignment-dropdown themed-select ${size === "compact" ? "compact" : ""}${open ? " open" : ""}${disabled ? " disabled" : ""}`}
      onBlur={event => {
        const nextTarget = event.relatedTarget;
        if (
          !(nextTarget instanceof Node) ||
          (!event.currentTarget.contains(nextTarget) && !menuRef.current?.contains(nextTarget))
        ) {
          close();
        }
      }}
    >
      <div className="assignment-trigger" onClick={openMenu}>
        <input
          ref={inputRef}
          role="combobox"
          aria-label={ariaLabel}
          aria-expanded={open && !disabled}
          aria-controls={open && !disabled ? listboxId : undefined}
          aria-autocomplete="list"
          aria-activedescendant={activeOptionId}
          autoComplete="off"
          value={open ? query : selected?.label ?? ""}
          placeholder={open ? "Search options..." : placeholder}
          disabled={disabled}
          onFocus={() => {
            if (disabled) return;
            setOpen(true);
          }}
          onChange={event => {
            if (!open) setOpen(true);
            setQuery(event.target.value);
          }}
          onKeyDown={onInputKeyDown}
        />
        <button
          type="button"
          className="assignment-trigger-toggle"
          tabIndex={-1}
          onClick={event => {
            event.stopPropagation();
            if (disabled) return;
            if (open) {
              close();
            } else {
              setOpen(true);
            }
            focusInput();
          }}
          disabled={disabled}
          aria-label={open ? "Close options" : "Open options"}
        >
          <SelectIcon open={open} />
        </button>
      </div>

      {open && !disabled ? (
        <DropdownPortal anchorRef={rootRef} className="assignment-menu">
        <div ref={menuRef}>
          <div className="assignment-list" style={{ maxHeight: 220 }} role="listbox" id={listboxId} aria-label={ariaLabel}>
            {filteredOptions.length > 0 ? filteredOptions.map((option, index) => (
              <div
                key={option.value}
                id={optionId(index)}
                role="option"
                aria-selected={option.value === value}
                aria-disabled={option.disabled || undefined}
                className={
                  "assignment-row"
                  + (option.value === value ? " selected" : "")
                  + (index === activeIndex ? " active" : "")
                  + (option.disabled ? " locked" : "")
                }
                // Keep focus in the input so the combobox stays the focus owner.
                onMouseDown={event => event.preventDefault()}
                onMouseEnter={() => {
                  if (!option.disabled) setActiveIndex(index);
                }}
                onClick={() => choose(option)}
              >
                <span className="assignment-name">{option.label}</span>
                {option.meta ? <span className="assignment-code mono">{option.meta}</span> : null}
              </div>
            )) : (
              <div className="scope-empty" role="presentation">No matching options</div>
            )}
          </div>
        </div>
        </DropdownPortal>
      ) : null}
    </div>
  );
}
