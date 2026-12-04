import React, { useEffect, useRef, useState } from "react";
import {
  AgentEventsEnum,
  LiveAvatarSession,
  SessionEvent,
} from "@heygen/liveavatar-web-sdk";

const STATES = {
  IDLE: "IDLE",
  THINKING: "THINKING",
  SPEAKING: "SPEAKING",
  FINISHED: "FINISHED",
  ERROR: "ERROR",
};

const WISH_PROMPTS = [
  { label: "Wish", prefix: "Write a heartfelt Christmas wish for " },
  { label: "Learn", prefix: "Explain this clearly: " },
  { label: "Plan", prefix: "Help me plan step by step: " },
  { label: "Solve", prefix: "Break down and solve this: " },
  { label: "Gift", prefix: "Send an online Christmas gift greeting via WhatsApp or SMS to " },
];

export default function App() {
  const videoRef = useRef(null);
  const avatarRef = useRef(null);
  const wsRef = useRef(null);
  const sessionIdRef = useRef(null);
  const speakQueueRef = useRef(Promise.resolve());
  const abortSpeakRef = useRef(false);

  const [sessionId, setSessionId] = useState(null);
  const [connStatus, setConnStatus] = useState("DISCONNECTED");
  const [santaState, setSantaState] = useState(STATES.IDLE);
  const [muted, setMuted] = useState(false);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState([
    {
      role: "assistant",
      text: "Ho ho ho! Press 'Start Santa' to connect the live 3D North Pole workshop and share your Christmas wish.",
    },
  ]);

  const cleanupSession = async () => {
    abortSpeakRef.current = true;
    const sid = sessionIdRef.current;
    sessionIdRef.current = null;
    setSessionId(null);

    if (wsRef.current) {
      try {
        wsRef.current.close();
      } catch {}
      wsRef.current = null;
    }

    if (avatarRef.current) {
      try {
        await avatarRef.current.stop();
      } catch {}
      avatarRef.current = null;
    }

    if (sid) {
      try {
        await fetch("/api/session/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sid }),
          keepalive: true,
        });
      } catch {}
    }
    setConnStatus("DISCONNECTED");
    setSantaState(STATES.IDLE);
  };

  useEffect(() => {
    const onUnload = () => {
      const sid = sessionIdRef.current;
      if (sid) {
        navigator.sendBeacon(
          "/api/session/stop",
          new Blob([JSON.stringify({ session_id: sid })], {
            type: "application/json",
          })
        );
      }
    };
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      cleanupSession();
    };
  }, []);

  useEffect(() => {
    if (videoRef.current) {
      videoRef.current.muted = muted;
    }
  }, [muted]);

  const enqueueAudioChunks = (chunks) => {
    if (!chunks || !chunks.length) return;
    abortSpeakRef.current = false;
    speakQueueRef.current = speakQueueRef.current.then(async () => {
      const session = avatarRef.current;
      if (!session || abortSpeakRef.current) return;
      for (const chunk of chunks) {
        if (abortSpeakRef.current || !avatarRef.current) break;
        session.repeatAudio(chunk);
        await new Promise((r) => setTimeout(r, 120));
      }
    });
  };

  const startSanta = async () => {
    setErrorMsg("");
    setConnStatus("CONNECTING");
    setLoading(true);
    try {
      await cleanupSession();
      setConnStatus("CONNECTING");

      const res = await fetch("/api/session/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Failed to create LiveAvatar session.");
      }

      sessionIdRef.current = data.session_id;
      setSessionId(data.session_id);

      // Connect per-session backend state WebSocket
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${window.location.host}/ws/${data.session_id}`);
      ws.onmessage = (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          if (payload.type === "state" && payload.state) {
            setSantaState(payload.state);
            if (payload.detail) setErrorMsg(payload.detail);
          }
        } catch {}
      };
      wsRef.current = ws;

      // Initialize official LiveAvatar Web SDK session
      const session = new LiveAvatarSession(data.session_token);
      avatarRef.current = session;

      session.on(SessionEvent.SESSION_STREAM_READY, () => {
        if (videoRef.current) {
          session.attach(videoRef.current);
          videoRef.current.muted = muted;
        }
        setConnStatus("CONNECTED");
        setSantaState(STATES.IDLE);
      });

      session.on(AgentEventsEnum.AVATAR_SPEAK_STARTED, () => {
        setSantaState(STATES.SPEAKING);
      });

      session.on(AgentEventsEnum.AVATAR_SPEAK_ENDED, () => {
        setSantaState(STATES.FINISHED);
        setTimeout(() => {
          setSantaState((cur) => (cur === STATES.FINISHED ? STATES.IDLE : cur));
        }, 600);
      });

      session.on(SessionEvent.SESSION_DISCONNECTED, () => {
        setConnStatus("DISCONNECTED");
        setSantaState(STATES.IDLE);
      });

      await session.start();
    } catch (err) {
      setConnStatus("ERROR");
      setSantaState(STATES.ERROR);
      setErrorMsg(err?.message || "Could not start LiveAvatar session.");
    } finally {
      setLoading(false);
    }
  };

  const sendMessage = async (e) => {
    e?.preventDefault();
    const text = input.trim();
    if (!text) return;
    if (!sessionIdRef.current) {
      setErrorMsg("Please click 'Start Santa' first to connect the live avatar.");
      setSantaState(STATES.ERROR);
      return;
    }

    setInput("");
    setErrorMsg("");
    setMessages((prev) => [...prev, { role: "user", text }]);
    setSantaState(STATES.THINKING);
    setLoading(true);

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sessionIdRef.current,
          message: text,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Santa AI failed to respond.");
      }

      setMessages((prev) => [...prev, { role: "assistant", text: data.reply }]);
      if (data.audio_chunks && data.audio_chunks.length > 0) {
        enqueueAudioChunks(data.audio_chunks);
      } else {
        setSantaState(STATES.IDLE);
      }
    } catch (err) {
      setSantaState(STATES.ERROR);
      setErrorMsg(err?.message || "Failed to send message.");
    } finally {
      setLoading(false);
    }
  };

  const stopSpeaking = async () => {
    abortSpeakRef.current = true;
    if (avatarRef.current) {
      try {
        avatarRef.current.interrupt();
      } catch {}
    }
    if (sessionIdRef.current) {
      try {
        await fetch("/api/stop-speaking", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: sessionIdRef.current }),
        });
      } catch {}
    }
    setSantaState(STATES.IDLE);
  };

  const replayAudio = async () => {
    if (!sessionIdRef.current) return;
    setErrorMsg("");
    try {
      const res = await fetch("/api/replay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionIdRef.current }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Nothing to replay yet.");
      enqueueAudioChunks(data.audio_chunks);
    } catch (err) {
      setErrorMsg(err?.message || "Replay failed.");
    }
  };

  return (
    <div className="workshop-root">
      <header className="workshop-header">
        <div className="brand">
          <span className="brand-badge">NORTH POLE LIVE</span>
          <h1>Santa AI Workshop</h1>
        </div>
        <div className="status-pills">
          <span className={`pill conn-${connStatus.toLowerCase()}`}>{connStatus}</span>
          <span className={`pill state-${santaState.toLowerCase()}`}>SANTA: {santaState}</span>
        </div>
      </header>

      <main className="workshop-grid">
        <section className="stage-panel">
          <div className="video-frame">
            <video ref={videoRef} autoPlay playsInline className="santa-video" />
            {connStatus !== "CONNECTED" && (
              <div className="stage-overlay">
                <div className="stage-card">
                  <h2>Christmas Workshop Live Stage</h2>
                  <p>
                    {connStatus === "CONNECTING"
                      ? "Connecting to HeyGen LiveAvatar (Lite Mode)..."
                      : "Click Start Santa to stream the real-time 3D Santa avatar."}
                  </p>
                  {errorMsg && <p className="error-box">{errorMsg}</p>}
                  <button
                    className="btn btn-primary"
                    onClick={startSanta}
                    disabled={loading}
                  >
                    {loading ? "Starting..." : connStatus === "ERROR" ? "Retry Start Santa" : "Start Santa"}
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="controls-bar">
            <button
              className="btn btn-primary"
              onClick={startSanta}
              disabled={loading || connStatus === "CONNECTING"}
            >
              {sessionId ? "Restart Santa" : "Start Santa"}
            </button>
            <button
              className="btn btn-danger"
              onClick={stopSpeaking}
              disabled={!sessionId}
            >
              Stop Speaking
            </button>
            <button
              className="btn btn-secondary"
              onClick={replayAudio}
              disabled={!sessionId}
            >
              Replay Audio
            </button>
            <button
              className="btn btn-secondary"
              onClick={() => setMuted((m) => !m)}
            >
              {muted ? "Unmute" : "Mute"}
            </button>
          </div>
        </section>

        <section className="chat-panel">
          <div className="chat-header">
            <span>Santa Chat</span>
            {loading && <span className="thinking-dot">Thinking...</span>}
          </div>

          {errorMsg && connStatus === "CONNECTED" && (
            <div className="error-banner">
              <span>{errorMsg}</span>
              <button className="btn-link" onClick={startSanta}>
                Reconnect
              </button>
            </div>
          )}

          <div className="chat-history">
            {messages.map((m, idx) => (
              <div key={idx} className={`msg msg-${m.role}`}>
                <div className="msg-author">{m.role === "user" ? "You" : "Santa"}</div>
                <div className="msg-body">{m.text}</div>
              </div>
            ))}
          </div>

          <div className="wish-chips">
            {WISH_PROMPTS.map((w) => (
              <button
                key={w.label}
                type="button"
                className="chip"
                onClick={() => setInput(w.prefix)}
              >
                {w.label}
              </button>
            ))}
          </div>

          <form className="chat-form" onSubmit={sendMessage}>
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Share your Christmas wish or message..."
              disabled={loading}
            />
            <button type="submit" className="btn btn-primary" disabled={loading || !input.trim()}>
              {loading ? "..." : "Send"}
            </button>
          </form>
        </section>
      </main>
    </div>
  );
}
