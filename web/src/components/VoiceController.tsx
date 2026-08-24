"use client";

import { useCallback, useEffect, useRef } from "react";
import { useStore } from "@/lib/store";
import type { Intent } from "@/lib/types";

const WS_URL =
  "wss://api.deepgram.com/v1/listen?model=nova-2&smart_format=true&punctuate=true&language=en&endpointing=500&interim_results=true";

/* Double-clap trigger tuning */
const CLAP_SPIKE_LEVEL = 0.55;
const CLAP_QUIET_LEVEL = 0.12;
const CLAP_WINDOW_MS = 500;
const CLAP_COOLDOWN_MS = 1500;
const CLAP_POLL_MS = 40;

/* Clap-mode auto-stop tuning (no key-release exists for a clap) */
const CLAP_SILENCE_STOP_MS = 1500;
const CLAP_NO_SPEECH_STOP_MS = 4000;
const CLAP_MAX_DURATION_MS = 8000;

type SpeechRecognitionLike = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  start(): void;
  stop(): void;
  onresult: ((e: {
    resultIndex: number;
    results: { length: number } & Record<
      number,
      { isFinal: boolean } & Record<number, { transcript: string }>
    >;
  }) => void) | null;
  onend: (() => void) | null;
  onerror: ((e: unknown) => void) | null;
};

function getBrowserRecognition():
  | (new () => SpeechRecognitionLike)
  | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

function speak(text: string) {
  try {
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.05;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(u);
  } catch {
    /* speech synthesis unavailable */
  }
}

export default function VoiceController() {
  const recorderRef = useRef<MediaRecorder | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const browserRecRef = useRef<SpeechRecognitionLike | null>(null);
  const finalTranscriptRef = useRef("");
  const busyRef = useRef(false);

  /* Clap monitor (persistent analyser) + clap-mode stop timers */
  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const monitorStreamRef = useRef<MediaStream | null>(null);
  const clapPollTimerRef = useRef<number | null>(null);
  const lastSpikeAtRef = useRef(0);
  const wasQuietRef = useRef(true);
  const lastTriggerAtRef = useRef(0);

  const silenceTimerRef = useRef<number | null>(null);
  const capTimerRef = useRef<number | null>(null);
  const lastSpeechAtRef = useRef(0);
  const heardSpeechRef = useRef(false);

  const executeIntent = useCallback(async (intent: Intent) => {
    await useStore.getState().executeIntent(intent);
  }, []);

  const processTranscript = useCallback(
    async (
      transcript: string,
      exec: (i: Intent) => Promise<void>
    ) => {
      const store = useStore.getState();
      try {
        const res = await fetch("/api/intent", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ transcript }),
        });
        const intent: Intent = await res.json();

        if (intent.action === "cancel") {
          store.setPendingIntent(null);
          exec(intent);
          return;
        }
        if (intent.action === "recenter") {
          exec(intent);
          return;
        }
        if (
          intent.action === "unknown" ||
          !intent.query ||
          intent.query.trim().length < 2
        ) {
          store.setPendingIntent({
            action: "unknown",
            reply:
              intent.reply ?? "Sorry, I did not catch a valid command. Try again.",
          });
          speak(store.statusMessage || "Command not recognized.");
          return;
        }

        store.setPendingIntent(null);
        speak(
          intent.action === "navigate"
            ? `Navigating to ${intent.query}.`
            : `Searching for ${intent.query}.`
        );
        await exec(intent);
      } catch (err) {
        console.error("intent parse error", err);
        store.setStatusMessage("Could not interpret that command.");
      }
    },
    []
  );

  const stopListening = useCallback(async () => {
    if (silenceTimerRef.current !== null) {
      clearInterval(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
    if (capTimerRef.current !== null) {
      clearTimeout(capTimerRef.current);
      capTimerRef.current = null;
    }
    if (!busyRef.current) return;
    busyRef.current = false;
    try {
      recorderRef.current?.stop();
    } catch {
      /* already stopped */
    }
    try {
      browserRecRef.current?.stop();
    } catch {
      /* not started */
    }
    setTimeout(() => {
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.close();
      }
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }, 400);
    useStore.getState().setListening(false);
  }, []);

  const startBrowserRecognition = useCallback(() => {
    const Ctor = getBrowserRecognition();
    const store = useStore.getState();
    if (!Ctor) {
      store.setStatusMessage(
        "Voice unavailable: invalid Deepgram key and this browser has no built-in speech recognition."
      );
      busyRef.current = false;
      return;
    }
    const rec = new Ctor();
    browserRecRef.current = rec;
    rec.lang = "en-US";
    rec.continuous = false;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        const text = r[0]?.transcript ?? "";
        if (r.isFinal) finalTranscriptRef.current += ` ${text}`;
        else interim += text;
      }
      useStore
        .getState()
        .setTranscript(`${finalTranscriptRef.current} ${interim}`.trim());
      if (finalTranscriptRef.current.trim() || interim.trim()) {
        lastSpeechAtRef.current = Date.now();
        heardSpeechRef.current = true;
      }
    };
    rec.onend = () => {
      browserRecRef.current = null;
      useStore.getState().setListening(false);
      const transcript = finalTranscriptRef.current.trim();
      useStore.getState().setTranscript(transcript);
      if (transcript.length > 1 && !busyRef.current) {
        void processTranscript(transcript, executeIntent);
      }
      busyRef.current = false;
    };
    rec.onerror = () => {
      /* onend fires after onerror and handles state reset */
    };
    try {
      rec.start();
      useStore.getState().setListening(true);
    } catch {
      busyRef.current = false;
    }
  }, [executeIntent, processTranscript]);

  const startListening = useCallback(
    async (trigger: "push" | "clap" = "push") => {
      const store = useStore.getState();
      if (store.listening || busyRef.current) return;
      busyRef.current = true;
      store.setTranscript("");
      finalTranscriptRef.current = "";

      /* Clap starts have no key-release: arm silence/max-duration auto-stop. */
      if (trigger === "clap") {
        lastSpeechAtRef.current = Date.now();
        heardSpeechRef.current = false;
        if (silenceTimerRef.current !== null)
          clearInterval(silenceTimerRef.current);
        silenceTimerRef.current = window.setInterval(() => {
          const s = useStore.getState();
          if (!s.listening && !busyRef.current) {
            if (silenceTimerRef.current !== null) {
              clearInterval(silenceTimerRef.current);
              silenceTimerRef.current = null;
            }
            if (capTimerRef.current !== null) {
              clearTimeout(capTimerRef.current);
              capTimerRef.current = null;
            }
            return;
          }
          const limit = heardSpeechRef.current
            ? CLAP_SILENCE_STOP_MS
            : CLAP_NO_SPEECH_STOP_MS;
          if (Date.now() - lastSpeechAtRef.current >= limit) {
            void stopListening();
          }
        }, 200);
        if (capTimerRef.current !== null) clearTimeout(capTimerRef.current);
        capTimerRef.current = window.setTimeout(() => {
          void stopListening();
        }, CLAP_MAX_DURATION_MS);
      }

    let token: string | null = null;
    try {
      const res = await fetch("/api/voice-token", { method: "POST" });
      if (res.ok) {
        token = (await res.json()).token;
      }
    } catch {
      /* network issue — fall through to browser recognition */
    }
    if (!token) {
      startBrowserRecognition();
      return;
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      store.setStatusMessage("Microphone permission denied.");
      busyRef.current = false;
      return;
    }
    streamRef.current = stream;

    const ws = new WebSocket(WS_URL);
    wsRef.current = ws;

    const recorder = new MediaRecorder(stream, {
      mimeType: MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm",
    });
    recorderRef.current = recorder;

    ws.onopen = () => {
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0 && ws.readyState === WebSocket.OPEN) {
          ws.send(e.data);
        }
      };
      recorder.start(250);
      useStore.getState().setListening(true);
    };

    ws.onmessage = (event) => {
      const data = JSON.parse(event.data as string);
      const alt = data?.channel?.alternatives?.[0];
      if (!alt?.transcript) return;
      lastSpeechAtRef.current = Date.now();
      heardSpeechRef.current = true;
      if (data.is_final) {
        finalTranscriptRef.current += ` ${alt.transcript}`;
      }
      useStore
        .getState()
        .setTranscript(
          `${finalTranscriptRef.current} ${alt.transcript}`.trim()
        );
    };

    ws.onclose = () => {
      const transcript = finalTranscriptRef.current.trim();
      useStore.getState().setTranscript(transcript);
      if (transcript.length > 1 && !busyRef.current) {
        void processTranscript(transcript, executeIntent);
      }
      busyRef.current = false;
    };
    ws.onerror = () => {
      useStore.getState().setStatusMessage("Speech service error.");
      busyRef.current = false;
    };
  }, [executeIntent, startBrowserRecognition, stopListening, processTranscript]);

  /* Double-clap trigger: cheap persistent mic amplitude monitor. */
  const pollClaps = useCallback(() => {
    const analyser = analyserRef.current;
    if (!analyser) return;
    if (useStore.getState().listening || busyRef.current) return;

    const buf = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(buf);
    let peak = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = Math.abs(buf[i] - 128) / 128;
      if (v > peak) peak = v;
    }

    const now = Date.now();
    if (peak >= CLAP_SPIKE_LEVEL && wasQuietRef.current) {
      wasQuietRef.current = false;
      if (now - lastTriggerAtRef.current < CLAP_COOLDOWN_MS) return;
      if (now - lastSpikeAtRef.current <= CLAP_WINDOW_MS) {
        lastSpikeAtRef.current = 0;
        lastTriggerAtRef.current = now;
        useStore.getState().setStatusMessage("Clap detected — listening…");
        void startListening("clap");
      } else {
        lastSpikeAtRef.current = now;
      }
    } else if (peak < CLAP_QUIET_LEVEL) {
      wasQuietRef.current = true;
    }
  }, [startListening]);

  const ensureClapMonitor = useCallback(() => {
    if (analyserRef.current || typeof window === "undefined") return;
    const Ctor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext?: typeof AudioContext })
        .webkitAudioContext;
    if (!Ctor || !navigator.mediaDevices?.getUserMedia) return;

    void (async () => {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: true,
        });
        const ctx = new Ctor();
        if (ctx.state === "suspended") await ctx.resume().catch(() => {});
        const source = ctx.createMediaStreamSource(stream);
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 1024;
        source.connect(analyser);

        monitorStreamRef.current = stream;
        audioCtxRef.current = ctx;
        analyserRef.current = analyser;
        if (clapPollTimerRef.current === null) {
          clapPollTimerRef.current = window.setInterval(
            pollClaps,
            CLAP_POLL_MS
          );
        }
      } catch {
        /* Mic denied — clap trigger stays off; Space/mic button unaffected. */
      }
    })();
  }, [pollClaps]);

  const confirmPending = useCallback(
    (confirmed: boolean) => {
      const store = useStore.getState();
      const pending = store.pendingIntent;
      if (!pending) return;
      store.setPendingIntent(null);
      if (confirmed) {
        if (pending.action === "navigate" || pending.action === "search") {
          void executeIntent(pending);
        }
      } else {
        store.setStatusMessage("Cancelled.");
        speak("Cancelled.");
      }
    },
    [executeIntent]
  );

  useEffect(() => {
    const isTypingTarget = (t: EventTarget | null) =>
      t instanceof HTMLInputElement ||
      t instanceof HTMLTextAreaElement ||
      t instanceof HTMLSelectElement;

    const onKeyDown = (e: KeyboardEvent) => {
      if (isTypingTarget(e.target)) return;
      if (e.code === "Space") {
        e.preventDefault();
        void startListening();
      } else if (e.code === "Enter" && useStore.getState().pendingIntent) {
        e.preventDefault();
        void confirmPending(true);
      } else if (e.code === "Escape") {
        void confirmPending(false);
      } else if (e.code === "ArrowLeft") {
        useStore.getState().nudgeHeading(-4);
      } else if (e.code === "ArrowRight") {
        useStore.getState().nudgeHeading(4);
      }
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === "Space") {
        e.preventDefault();
        void stopListening();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
    };
  }, [startListening, stopListening, confirmPending]);

  /* Audio autoplay policies require a user gesture before mic analysis. */
  useEffect(() => {
    const onGesture = () => ensureClapMonitor();
    window.addEventListener("pointerdown", onGesture, { once: true });
    window.addEventListener("keydown", onGesture, { once: true });
    return () => {
      window.removeEventListener("pointerdown", onGesture);
      window.removeEventListener("keydown", onGesture);
    };
  }, [ensureClapMonitor]);

  /* Tear down clap monitor resources. */
  useEffect(() => {
    return () => {
      if (clapPollTimerRef.current !== null) {
        clearInterval(clapPollTimerRef.current);
        clapPollTimerRef.current = null;
      }
      if (silenceTimerRef.current !== null) {
        clearInterval(silenceTimerRef.current);
        silenceTimerRef.current = null;
      }
      if (capTimerRef.current !== null) {
        clearTimeout(capTimerRef.current);
        capTimerRef.current = null;
      }
      monitorStreamRef.current?.getTracks().forEach((t) => t.stop());
      void audioCtxRef.current?.close().catch(() => {});
    };
  }, []);

  return null;
}
