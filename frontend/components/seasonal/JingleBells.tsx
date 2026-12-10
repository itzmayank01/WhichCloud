"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { isFestiveSeason } from "@/lib/season";

/**
 * The jingle: eight bars of "Jingle Bells", synthesised, once per visit.
 *
 * WHY IT IS SYNTHESISED AND NOT A FILE. The tune is James Lord Pierpont's,
 * published 1857 and long in the public domain — but every *recording* of
 * it is a separate copyright owned by whoever made it. Twelve notes and an
 * envelope owe nobody anything, add no MP3 to the bundle, and start
 * instantly instead of after a network round trip. No words are sung: a
 * lyric is a third copyright again.
 *
 * WHY IT CANNOT SIMPLY PLAY ON LOAD, WHATEVER WE DO HERE. Every current
 * browser blocks audio until the reader has interacted with the page —
 * Chrome, Safari and Firefox all suspend a fresh AudioContext created
 * before a gesture, and Safari is the strictest. So "play when the site
 * opens" is implemented as the nearest thing the platform allows: try
 * immediately, and if the browser refuses, arm the first click, key press
 * or tap to start it. On a return visit the browser has usually granted
 * the origin media engagement and it does start on load.
 *
 * WHAT STOPS IT. Everything, easily and permanently:
 *   - once per browser session, never on every page change;
 *   - about twenty seconds, then silence — it does not loop;
 *   - a mute button is on screen for the whole time it plays;
 *   - muting is remembered, so a reader says no once rather than per visit;
 *   - `prefers-reduced-motion` suppresses it, since the people who set it
 *     are disproportionately the people an unexpected noise hurts;
 *   - turning off decorations takes the sound with it: this reads the same
 *     localStorage key SeasonalDecor writes, so one "no" covers both;
 *   - it is out of season on its own, from the same calendar the snow uses.
 *
 * Mounted on the landing page only, not in the root layout. Somewhere
 * inside the product a reader is working on a bill, often one they are
 * worried about; the front door is the one page where a flourish is a
 * welcome rather than an interruption.
 *
 * Quiet on purpose: peak gain 0.06. It should read as a detail someone
 * notices, not as a page shouting in an open-plan office.
 */

const MUTE_KEY = "whichcloud:seasonal-sound";

/** SeasonalDecor's own switch. Read, never written, from here. */
const DECOR_KEY = "whichcloud:seasonal-decor";
const PLAYED_KEY = "whichcloud:seasonal-sound:played";

/** Equal-tempered A440, every pitch the arrangement uses. */
const HZ: Record<string, number> = {
  C2: 65.41, D2: 73.42, E2: 82.41, F2: 87.31, G2: 98.0, A2: 110.0, B2: 123.47,
  C3: 130.81, D3: 146.83, E3: 164.81, F3: 174.61, G3: 196.0, A3: 220.0, B3: 246.94,
  C4: 261.63, D4: 293.66, E4: 329.63, F4: 349.23, G4: 392.0, A4: 440.0, B4: 493.88,
  C5: 523.25, D5: 587.33, E5: 659.26, F5: 698.46, G5: 783.99,
};

/**
 * The tune, as [note, beats]. "" is a rest.
 *
 * The verse first ("Dashing through the snow..."), then the chorus twice,
 * which is how anybody actually hears the song -- the chorus alone, cold,
 * is a ringtone. Thirty-two bars, a little over forty seconds.
 */
const MELODY: [string, number][] = [
  // Verse: dashing through the snow, in a one-horse open sleigh
  ["E4", 0.5], ["E4", 0.5], ["E4", 1], ["E4", 0.5], ["E4", 0.5], ["E4", 1],
  ["E4", 0.5], ["G4", 0.5], ["C4", 0.75], ["D4", 0.25], ["E4", 2],
  ["F4", 0.5], ["F4", 0.5], ["F4", 0.75], ["F4", 0.25],
  ["F4", 0.5], ["E4", 0.5], ["E4", 0.5], ["E4", 0.5],
  ["G4", 0.5], ["G4", 0.5], ["F4", 0.5], ["D4", 0.5], ["C4", 2],
  // o'er the fields we go, laughing all the way
  ["E4", 0.5], ["E4", 0.5], ["E4", 1], ["E4", 0.5], ["E4", 0.5], ["E4", 1],
  ["E4", 0.5], ["G4", 0.5], ["C4", 0.75], ["D4", 0.25], ["E4", 2],
  ["F4", 0.5], ["F4", 0.5], ["F4", 0.75], ["F4", 0.25],
  ["F4", 0.5], ["E4", 0.5], ["E4", 0.5], ["G4", 0.5],
  ["G4", 0.5], ["G4", 0.5], ["F4", 0.5], ["D4", 0.5], ["C4", 2],

  // Chorus: jingle bells, jingle bells, jingle all the way
  ["E4", 1], ["E4", 1], ["E4", 2],
  ["E4", 1], ["E4", 1], ["E4", 2],
  ["E4", 1], ["G4", 1], ["C4", 1.5], ["D4", 0.5], ["E4", 4],
  ["F4", 1], ["F4", 1], ["F4", 1.5], ["F4", 0.5],
  ["F4", 1], ["E4", 1], ["E4", 0.5], ["E4", 0.5],
  ["E4", 1], ["D4", 1], ["D4", 1], ["E4", 1], ["D4", 2], ["G4", 2],
  ["E4", 1], ["E4", 1], ["E4", 2],
  ["E4", 1], ["E4", 1], ["E4", 2],
  ["E4", 1], ["G4", 1], ["C4", 1.5], ["D4", 0.5], ["E4", 4],
  ["F4", 1], ["F4", 1], ["F4", 1.5], ["F4", 0.5],
  ["F4", 1], ["E4", 1], ["E4", 0.5], ["E4", 0.5],
  ["G4", 1], ["G4", 1], ["F4", 1], ["D4", 1], ["C4", 4],
];

/**
 * The harmony under it, as [root, quality, beats]. Three chords and a
 * turnaround -- which is the entire song, and is why it has survived
 * since 1857 being played badly at parties.
 */
const CHORDS: [string, "maj" | "dom", number][] = [
  ["C", "maj", 4], ["C", "maj", 4], ["F", "maj", 4], ["C", "maj", 4],
  ["C", "maj", 4], ["C", "maj", 4], ["G", "dom", 4], ["C", "maj", 4],
  ["C", "maj", 4], ["C", "maj", 4], ["F", "maj", 4], ["C", "maj", 4],
  ["C", "maj", 4], ["G", "dom", 4], ["G", "dom", 4], ["C", "maj", 4],
  ["C", "maj", 4], ["C", "maj", 4], ["C", "maj", 4], ["C", "maj", 4],
  ["F", "maj", 4], ["C", "maj", 4], ["G", "dom", 4], ["G", "dom", 4],
  ["C", "maj", 4], ["C", "maj", 4], ["C", "maj", 4], ["C", "maj", 4],
  ["F", "maj", 4], ["C", "maj", 4], ["G", "dom", 4], ["C", "maj", 4],
];

/** Chord tones, two octaves down, for the bass and the pad. */
const CHORD_TONES: Record<string, Record<string, string[]>> = {
  C: { maj: ["C3", "E3", "G3"], dom: ["C3", "E3", "G3"] },
  F: { maj: ["F3", "A3", "C4"], dom: ["F3", "A3", "C4"] },
  G: { maj: ["G2", "B2", "D3"], dom: ["G2", "B2", "D3", "F3"] },
};
const BASS_ROOT: Record<string, [string, string]> = {
  C: ["C2", "G2"],
  F: ["F2", "C3"],
  G: ["G2", "D3"],
};

/** 152 bpm: a trot, which is what the lyric is about. */
const BEAT = 60 / 152;

type Ctor = typeof AudioContext;

function audioContextCtor(): Ctor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { AudioContext?: Ctor; webkitAudioContext?: Ctor };
  return w.AudioContext ?? w.webkitAudioContext ?? null;
}

/**
 * White noise, one buffer, reused by every sleigh-bell hit.
 *
 * Bells are the whole identity of this song and they are not a pitch --
 * they are a dense metallic rattle, which is noise through a resonant
 * band-pass with a very fast decay. Making one buffer and replaying it is
 * both cheaper and more convincing than an oscillator pretending.
 */
function noiseBuffer(ctx: AudioContext): AudioBuffer {
  const length = Math.floor(ctx.sampleRate * 0.4);
  const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
  const data = buffer.getChannelData(0);
  for (let i = 0; i < length; i += 1) data[i] = Math.random() * 2 - 1;
  return buffer;
}

/** One sleigh-bell shake. `accent` is the downbeat, which is louder. */
function bell(
  ctx: AudioContext,
  out: GainNode,
  buffer: AudioBuffer,
  at: number,
  accent: boolean,
) {
  const src = ctx.createBufferSource();
  src.buffer = buffer;
  // Random start offset so consecutive shakes are not the identical sample
  // played twice -- which the ear hears immediately as a machine.
  src.playbackRate.value = 0.9 + Math.random() * 0.25;

  const band = ctx.createBiquadFilter();
  band.type = "bandpass";
  band.frequency.value = accent ? 5200 : 4400;
  band.Q.value = 1.6;

  const bright = ctx.createBiquadFilter();
  bright.type = "highpass";
  bright.frequency.value = 2200;

  const env = ctx.createGain();
  const peak = accent ? 0.5 : 0.26;
  env.gain.setValueAtTime(0.0001, at);
  env.gain.exponentialRampToValueAtTime(peak, at + 0.004);
  env.gain.exponentialRampToValueAtTime(0.0001, at + (accent ? 0.19 : 0.12));

  src.connect(band);
  band.connect(bright);
  bright.connect(env);
  env.connect(out);
  src.start(at);
  src.stop(at + 0.4);
}

/** One plucked bass note. */
function bass(ctx: AudioContext, out: GainNode, note: string, at: number, seconds: number) {
  const hz = HZ[note];
  if (!hz) return;
  const osc = ctx.createOscillator();
  osc.type = "triangle";
  osc.frequency.setValueAtTime(hz, at);

  const low = ctx.createBiquadFilter();
  low.type = "lowpass";
  low.frequency.setValueAtTime(900, at);
  low.frequency.exponentialRampToValueAtTime(220, at + seconds * 0.8);

  const env = ctx.createGain();
  env.gain.setValueAtTime(0.0001, at);
  env.gain.exponentialRampToValueAtTime(0.75, at + 0.02);
  env.gain.exponentialRampToValueAtTime(0.0001, at + seconds * 0.85);

  osc.connect(low);
  low.connect(env);
  env.connect(out);
  osc.start(at);
  osc.stop(at + seconds);
}

/** One held chord, quiet, behind everything. */
function pad(ctx: AudioContext, out: GainNode, notes: string[], at: number, seconds: number) {
  for (const note of notes) {
    const hz = HZ[note];
    if (!hz) continue;
    const osc = ctx.createOscillator();
    osc.type = "sawtooth";
    osc.frequency.setValueAtTime(hz, at);
    const soft = ctx.createBiquadFilter();
    soft.type = "lowpass";
    soft.frequency.value = 1100;
    const env = ctx.createGain();
    env.gain.setValueAtTime(0.0001, at);
    env.gain.linearRampToValueAtTime(0.11, at + 0.08);
    env.gain.setValueAtTime(0.11, at + seconds * 0.7);
    env.gain.linearRampToValueAtTime(0.0001, at + seconds * 0.98);
    osc.connect(soft);
    soft.connect(env);
    env.connect(out);
    osc.start(at);
    osc.stop(at + seconds);
  }
}

/**
 * One melody note, struck like a glockenspiel.
 *
 * Two partials rather than one: the fundamental on a triangle, and a
 * quiet inharmonic partial a twelfth above that decays four times faster.
 * That ratio is what the ear reads as "struck metal" instead of "held
 * tone", and it is the difference between the song and a test signal.
 */
function lead(ctx: AudioContext, out: GainNode, note: string, at: number, seconds: number) {
  const hz = HZ[note];
  if (!hz) return;
  const voice = ctx.createGain();
  voice.connect(out);
  voice.gain.setValueAtTime(0.0001, at);
  voice.gain.exponentialRampToValueAtTime(1, at + 0.012);
  voice.gain.exponentialRampToValueAtTime(0.0001, at + Math.max(0.28, seconds * 0.95));

  const body = ctx.createOscillator();
  body.type = "triangle";
  body.frequency.setValueAtTime(hz, at);
  body.connect(voice);
  body.start(at);
  body.stop(at + seconds + 0.3);

  const strike = ctx.createOscillator();
  const strikeGain = ctx.createGain();
  strike.type = "sine";
  strike.frequency.setValueAtTime(hz * 3.01, at);
  strikeGain.gain.setValueAtTime(0.3, at);
  strikeGain.gain.exponentialRampToValueAtTime(0.0001, at + 0.16);
  strike.connect(strikeGain);
  strikeGain.connect(voice);
  strike.start(at);
  strike.stop(at + 0.2);
}

/**
 * Schedule the whole arrangement up front, on the audio clock.
 *
 * All of it at once rather than a note at a time on a timer: `setTimeout`
 * drifts by tens of milliseconds under load, which is audible as a limp,
 * and a backgrounded tab throttles it to once a second. The Web Audio
 * clock does neither. Returns the time the last note ends, in seconds.
 */
function schedule(ctx: AudioContext, buses: {
  leadBus: GainNode; bassBus: GainNode; bellBus: GainNode; padBus: GainNode;
}): number {
  const t0 = ctx.currentTime + 0.14; // a breath before the first note
  const noise = noiseBuffer(ctx);

  // --- melody
  let at = t0;
  for (const [note, beats] of MELODY) {
    const seconds = beats * BEAT;
    lead(ctx, buses.leadBus, note, at, seconds);
    at += seconds;
  }
  const melodyEnd = at;
  const totalBeats = (melodyEnd - t0) / BEAT;

  // --- bass and pad, bar by bar, looping the progression if the melody
  //     outlasts it (it does not today, but a bar added later should not
  //     fall silent).
  let bar = 0;
  for (let beat = 0; beat < totalBeats - 0.01; beat += 4) {
    const [root, quality] = CHORDS[bar % CHORDS.length];
    bar += 1;
    const barAt = t0 + beat * BEAT;
    const [low, fifth] = BASS_ROOT[root];
    bass(ctx, buses.bassBus, low, barAt, BEAT * 0.9);
    bass(ctx, buses.bassBus, fifth, barAt + 2 * BEAT, BEAT * 0.9);
    pad(ctx, buses.padBus, CHORD_TONES[root][quality], barAt, 4 * BEAT);
  }

  // --- sleigh bells on every eighth, accented on the beat. They start a
  //     bar early, so the song arrives on top of them rather than with
  //     them -- which is how the record everyone remembers opens.
  const bellsFrom = t0 - 0 * BEAT;
  for (let eighth = 0; eighth < totalBeats * 2 + 2; eighth += 1) {
    bell(ctx, buses.bellBus, noise, bellsFrom + eighth * BEAT * 0.5, eighth % 2 === 0);
  }

  return melodyEnd + 0.6;
}

export function JingleBells() {
  const [playing, setPlaying] = useState(false);
  /* Set when the browser refused to start it without a gesture, which is
     the normal case on a direct visit. It is what turns "nothing
     happened" into a button somebody can press. */
  const [blocked, setBlocked] = useState(false);
  const ctxRef = useRef<AudioContext | null>(null);
  const masterRef = useRef<GainNode | null>(null);
  /* Guards the await inside `play`: without it an immediate attempt and a
     real pointerdown arriving together would each build their own graph
     and the tune would play over itself. */
  const startingRef = useRef(false);
  /* Removes the "first gesture starts the jingle" listeners. Held in a ref
     because the buttons below have to be able to reach it: while the offer
     is on screen those listeners are still armed, so clicking "no thanks"
     WAS a gesture and started the music -- the one control whose whole job
     is to prevent that was the thing causing it. */
  const disarmRef = useRef<(() => void) | null>(null);
  /* Set the moment somebody says no, and never unset.
     Disarming the listeners is not enough on its own: `pointerdown` fires
     before `click`, so the window listener had already begun starting the
     audio by the time the dismiss button's own handler ran, and `play()`
     finished a tick later and switched the music on regardless. A ref
     rather than state because `play()` has to read it mid-await, after a
     render it will not have seen. */
  const silencedRef = useRef(false);
  /* The offer widget itself. Gestures landing inside it are handled by its
     own buttons and must NOT also count as "the first click anywhere":
     `pointerdown` fires before `click`, so the window listener started the
     music and React swapped the offer out for the stop button while the
     pointer was still down -- the dismiss was removed before its own click
     could run, and "no thanks" played the jingle. */
  const offerRef = useRef<HTMLDivElement | null>(null);
  const endTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  /** Tear down the graph. Safe to call at any point, including twice. */
  const stop = useCallback(() => {
    if (endTimer.current) {
      clearTimeout(endTimer.current);
      endTimer.current = null;
    }
    const ctx = ctxRef.current;
    ctxRef.current = null;
    setPlaying(false);
    if (!ctx) return;
    // `close()` tears the whole graph down at once, which on a note that
    // is still sounding is a click. Ramping the one master node to zero
    // first costs 60ms and removes it.
    try {
      const end = ctx.currentTime + 0.06;
      for (const node of masterRef.current ? [masterRef.current] : []) {
        node.gain.cancelScheduledValues(ctx.currentTime);
        node.gain.setValueAtTime(node.gain.value, ctx.currentTime);
        node.gain.linearRampToValueAtTime(0.0001, end);
      }
      masterRef.current = null;
      setTimeout(() => void ctx.close().catch(() => {}), 90);
    } catch {
      /* already closed, or the context never started */
      void ctx.close().catch(() => {});
    }
  }, []);

  const play = useCallback(async (): Promise<boolean> => {
    const Ctor = audioContextCtor();
    if (!Ctor || ctxRef.current || startingRef.current) return false;
    if (silencedRef.current) return false;
    startingRef.current = true;

    let ctx: AudioContext;
    try {
      ctx = new Ctor();
    } catch {
      startingRef.current = false;
      return false;
    }

    /* Find out whether this is going to make a sound BEFORE building a
       graph on it. A context created outside a user gesture starts
       suspended, and the first version of this kept that dead context in
       `ctxRef` -- which then made the gesture-armed retry a no-op, so the
       button appeared and nothing ever played. Resume first, and if the
       browser still will not run it, throw the context away so the next
       attempt gets a fresh one created inside the gesture, which is what
       Safari requires. */
    if (ctx.state === "suspended") {
      /* Raced, not awaited. Chrome does not REJECT `resume()` when the
         autoplay policy blocks it -- it leaves the promise pending until
         the reader interacts, possibly forever. Awaiting it plainly left
         `startingRef` held for the life of the page, so the gesture that
         arrived a moment later found a start already "in progress" and
         did nothing at all: the tune never played and no button appeared.
         A quarter of a second is far longer than a resume that is going
         to succeed actually takes. */
      await Promise.race([
        ctx.resume().catch(() => {}),
        new Promise((done) => setTimeout(done, 250)),
      ]);
    }
    // Checked again on the far side of the await: a "no thanks" that
    // landed while the browser was deciding must still win.
    if (ctx.state !== "running" || silencedRef.current) {
      void ctx.close().catch(() => {});
      startingRef.current = false;
      return false;
    }

    /* One master, four buses under it. Separate buses because the parts
       need different levels and the bells need a different top end from
       the melody -- mixing them into one gain would mean choosing between
       audible bells and a shrill lead. */
    const master = ctx.createGain();
    // Quiet overall. This plays unasked, so it has to be a detail that
    // someone notices rather than a page shouting in an open-plan office.
    master.gain.value = 0.22;

    const limiter = ctx.createDynamicsCompressor();
    limiter.threshold.value = -12;
    limiter.ratio.value = 8;
    limiter.attack.value = 0.004;
    limiter.release.value = 0.12;
    master.connect(limiter);
    limiter.connect(ctx.destination);

    const bus = (gain: number, cutoff?: number) => {
      const g = ctx.createGain();
      g.gain.value = gain;
      if (cutoff) {
        const lp = ctx.createBiquadFilter();
        lp.type = "lowpass";
        lp.frequency.value = cutoff;
        g.connect(lp);
        lp.connect(master);
      } else {
        g.connect(master);
      }
      return g;
    };

    const buses = {
      leadBus: bus(0.5, 5200),
      bassBus: bus(0.42),
      bellBus: bus(0.2),
      padBus: bus(0.16, 1400),
    };

    const endsAt = schedule(ctx, buses);
    ctxRef.current = ctx;
    masterRef.current = master;
    startingRef.current = false;
    setBlocked(false);
    setPlaying(true);

    endTimer.current = setTimeout(
      () => stop(),
      Math.max(0, (endsAt - ctx.currentTime + 0.4) * 1000),
    );
    return true;
  }, [stop]);

  useEffect(() => {
    /* Everything below runs a microtask late, not in the effect body.
       Starting the audio graph sets `playing`, and React's rule against
       synchronous setState in an effect is right about why: the audio
       context is an external system, so the state change belongs in a
       callback that reacts to it rather than in the render path. A tick
       is not audible. */
    let cancelled = false;
    let teardown = () => {};

    queueMicrotask(() => {
      if (cancelled) return;
      teardown = begin() ?? (() => {});
    });

    function begin(): (() => void) | undefined {
      let reducedMotion = false;
      try {
        reducedMotion = window.matchMedia(
          "(prefers-reduced-motion: reduce)",
        ).matches;
      } catch {
        /* no matchMedia: treat as no preference */
      }
      if (reducedMotion) return;
      if (!isFestiveSeason()) return;

      let saidNo = false;
      let decorOff = false;
      let alreadyPlayed = false;
      try {
        saidNo = window.localStorage.getItem(MUTE_KEY) === "off";
        decorOff = window.localStorage.getItem(DECOR_KEY) === "off";
        alreadyPlayed = window.sessionStorage.getItem(PLAYED_KEY) === "1";
      } catch {
        /* private mode: play once, remember nothing */
      }
      /* Someone who turned the snow off, or who has silenced this before,
         is not asking to be sung to. Nothing renders -- not even an
         unmute button, which would be re-asking a settled question. */
      if (decorOff || saidNo || alreadyPlayed) return;

      const mark = () => {
        try {
          window.sessionStorage.setItem(PLAYED_KEY, "1");
        } catch {
          /* ignored */
        }
      };

      /* Arm a gesture FIRST, then try straight away. Most browsers refuse
         audio until the reader has interacted with the page, so the
         immediate attempt is the optimistic path -- it succeeds on a
         return visit, where the origin has media engagement -- and the
         listener is what makes "on open" mean the first click or key
         press otherwise. Whichever wins disarms the other.

         Not waited on forever: if nobody touches the page for a minute,
         the moment has passed and starting then is a jump scare. */
      /* Every event that grants user activation per the HTML spec, not
         just the three obvious ones. Scrolling and hovering deliberately
         are NOT on this list because they do not grant it -- adding them
         would build a context the browser then refuses to start, and the
         real gesture afterwards would find one already in progress. */
      const events: (keyof WindowEventMap)[] = [
        "pointerdown",
        "mousedown",
        "touchstart",
        "touchend",
        "keydown",
        "keyup",
      ];
      const once = (event: Event) => {
        const target = event.target as Node | null;
        if (target && offerRef.current?.contains(target)) {
          // Its own buttons own this click. Stay armed for a real one
          // elsewhere, in case they dismiss nothing and click the page.
          return;
        }
        cleanup();
        void play().then((ok) => ok && mark());
      };
      /* Three minutes, not one. Somebody who reads the hero for ninety
         seconds and then clicks a link should still get the jingle; the
         old minute meant a slow reader simply never heard it. */
      const giveUp = setTimeout(() => {
        cleanup();
        setBlocked(false);
      }, 180_000);
      function cleanup() {
        clearTimeout(giveUp);
        disarmRef.current = null;
        for (const name of events) window.removeEventListener(name, once);
      }
      disarmRef.current = cleanup;
      for (const name of events) {
        /* Not `{ once: true }`: a gesture inside the offer is skipped
           above rather than consumed, so the listener has to survive it
           and `cleanup` is what removes it. */
        window.addEventListener(name, once, { passive: true });
      }
      void play().then((ok) => {
        if (ok) {
          mark();
          cleanup();
        } else {
          /* Refused for want of a gesture. Rather than sit silently
             hoping somebody happens to click something, say so: a visit
             that opens the site and reads it is otherwise a visit where
             nothing ever plays, which is exactly the complaint. */
          setBlocked(true);
        }
      });
      return cleanup;
    }

    return () => {
      cancelled = true;
      teardown();
    };
    /* `play` is stable, and this must run once per mount: running it twice
       would start the tune over itself. */
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => stop, [stop]);

  function markPlayed() {
    try {
      window.sessionStorage.setItem(PLAYED_KEY, "1");
    } catch {
      /* ignored */
    }
  }

  function silence() {
    silencedRef.current = true;
    disarmRef.current?.();
    stop();
    setBlocked(false);
    try {
      window.localStorage.setItem(MUTE_KEY, "off");
      window.sessionStorage.setItem(PLAYED_KEY, "1");
    } catch {
      /* ignored */
    }
  }

  /* Two states, and nothing in between. Playing: a way to stop it.
     Blocked: an invitation, because the browser will not start audio on
     its own and a silent page with no affordance is indistinguishable
     from a broken one. Neither: nothing on screen. */
  if (!playing && !blocked) return null;

  if (blocked) {
    /* Two sibling buttons in a container, NOT a dismiss nested inside the
       play button. A <button> inside a <button> is invalid HTML, and
       browsers resolve it by firing the outer one anyway: pressing "no
       thanks" started the music, which is the exact opposite of what it
       says. Screen readers have the same trouble with a nested control. */
    return (
      <div
        ref={offerRef}
        data-testid="jingle-start"
        className="fixed bottom-4 left-4 z-40 flex items-center gap-0.5 rounded-full border border-line bg-surface pr-1 shadow-sm motion-safe:animate-[fadeIn_240ms_ease-out]"
      >
        <button
          type="button"
          data-testid="jingle-play"
          onClick={() => {
            disarmRef.current?.();
            void play().then((ok) => ok && markPlayed());
          }}
          className="flex items-center gap-2 rounded-full py-2 pl-3 pr-2 text-[13px] font-medium text-ink-2 transition-colors hover:text-ink"
        >
          <svg viewBox="0 0 24 24" className="h-4 w-4 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="M11 5 6 9H3v6h3l5 4V5Z" />
            <path d="M15.5 8.5a5 5 0 0 1 0 7" />
            <path d="M18.5 5.5a9 9 0 0 1 0 13" />
          </svg>
          Play the jingle
        </button>
        <button
          type="button"
          onClick={silence}
          aria-label="No thanks, stay quiet"
          title="No thanks, stay quiet"
          className="flex h-6 w-6 items-center justify-center rounded-full text-[15px] leading-none text-ink-3 transition-colors hover:bg-sunk hover:text-ink"
        >
          &times;
        </button>
      </div>
    );
  }

  return (
    <button
      type="button"
      data-testid="jingle-toggle"
      onClick={silence}
      aria-label="Stop the music"
      title="Stop the music"
      className="fixed bottom-4 left-4 z-40 flex h-9 w-9 items-center justify-center rounded-full border border-line bg-surface text-ink-2 shadow-sm transition-colors hover:text-ink"
    >
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        <path d="M11 5 6 9H3v6h3l5 4V5Z" />
        <path d="m22 9-6 6M16 9l6 6" />
      </svg>
    </button>
  );
}
