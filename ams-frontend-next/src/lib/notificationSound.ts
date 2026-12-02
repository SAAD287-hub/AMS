"use client";

/**
 * Notification chime, synthesised with Web Audio so there is no asset to
 * ship or cache. Browsers only allow audio after the user has interacted with
 * the page, so the context is created/resumed on the first pointer or key
 * press (see `primeNotificationAudio`). Until then `playNotificationSound`
 * is a silent no-op rather than an error.
 */

type Tone = { frequency: number; start: number; duration: number; gain: number };

// Two soft rising notes for ordinary updates; a third, higher note for
// warnings and critical items so they are distinguishable by ear.
const CHIMES: Record<"info" | "warning" | "critical", Tone[]> = {
  info: [
    { frequency: 880, start: 0, duration: 0.18, gain: 0.16 },
    { frequency: 1318.5, start: 0.11, duration: 0.26, gain: 0.13 },
  ],
  warning: [
    { frequency: 784, start: 0, duration: 0.16, gain: 0.17 },
    { frequency: 1046.5, start: 0.1, duration: 0.18, gain: 0.15 },
    { frequency: 1318.5, start: 0.2, duration: 0.28, gain: 0.13 },
  ],
  critical: [
    { frequency: 988, start: 0, duration: 0.14, gain: 0.18 },
    { frequency: 988, start: 0.17, duration: 0.14, gain: 0.18 },
    { frequency: 1480, start: 0.34, duration: 0.3, gain: 0.15 },
  ],
};

// Never chime more than once in this window, even if several tabs or a
// burst of events ask at once.
const MIN_GAP_MS = 1200;

let context: AudioContext | null = null;
let lastPlayedAt = 0;
let primed = false;

function getContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (context) return context;
  const Ctor = window.AudioContext
    ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  try {
    context = new Ctor();
  } catch {
    context = null;
  }
  return context;
}

// Events that count as user activation in current browsers. pointerdown from
// touch and some keys (Escape) do not, so we keep listening until the
// context is actually running.
const UNLOCK_EVENTS = ["pointerdown", "pointerup", "click", "touchend", "keydown"] as const;

/** Unlock audio on user gestures until it works. Safe to call repeatedly. */
export function primeNotificationAudio() {
  if (primed || typeof window === "undefined") return;
  primed = true;
  const detach = () => UNLOCK_EVENTS.forEach(name => window.removeEventListener(name, unlock, true));
  function unlock() {
    const ctx = getContext();
    if (!ctx) {
      detach();
      return;
    }
    if (ctx.state === "running") {
      detach();
      return;
    }
    void ctx.resume().then(() => {
      if (ctx.state === "running") detach();
    }).catch(() => undefined);
  }
  UNLOCK_EVENTS.forEach(name => window.addEventListener(name, unlock, true));
}

export function chimeFor(severity: string | null | undefined): Tone[] {
  if (severity === "critical") return CHIMES.critical;
  if (severity === "warning") return CHIMES.warning;
  return CHIMES.info;
}

export function playNotificationSound(severity?: string | null) {
  const now = Date.now();
  if (now - lastPlayedAt < MIN_GAP_MS) return;
  const ctx = getContext();
  if (!ctx) return;
  if (ctx.state !== "running") {
    // Once the page has had any user activation, resume() succeeds even
    // outside a gesture; before that it stays suspended and we stay quiet.
    lastPlayedAt = now;
    void ctx.resume().then(() => {
      if (ctx.state === "running") chime(ctx, severity);
    }).catch(() => undefined);
    return;
  }
  lastPlayedAt = now;
  chime(ctx, severity);
}

function chime(ctx: AudioContext, severity?: string | null) {

  const master = ctx.createGain();
  master.gain.value = 0.9;
  master.connect(ctx.destination);

  const t0 = ctx.currentTime + 0.01;
  for (const tone of chimeFor(severity)) {
    const osc = ctx.createOscillator();
    const env = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(tone.frequency, t0 + tone.start);
    // Quick attack, exponential tail: a bell-like ping rather than a beep.
    env.gain.setValueAtTime(0.0001, t0 + tone.start);
    env.gain.exponentialRampToValueAtTime(tone.gain, t0 + tone.start + 0.015);
    env.gain.exponentialRampToValueAtTime(0.0001, t0 + tone.start + tone.duration);
    osc.connect(env);
    env.connect(master);
    osc.start(t0 + tone.start);
    osc.stop(t0 + tone.start + tone.duration + 0.05);
  }
}
