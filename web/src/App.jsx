import { useEffect, useRef, useState } from "react";

const EXAMPLES = [
  "What was the total market value of all accounts in USD on 2026-09-30?",
  "Which account had the highest return in Q3 2026, excluding deposits and withdrawals?",
  "How much was paid in fees in 2026, by account?",
  "What is the realized gain on all sales in 2026?",
  "What share of the total portfolio was in equities on 2026-06-30?",
  "What was the bond fund's dividend yield in 2025?",
];

function formatCell(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") {
    return Number.isInteger(value)
      ? value.toLocaleString("en-US")
      : value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  }
  return String(value);
}

async function errorMessage(response) {
  try {
    const body = await response.json();
    if (Array.isArray(body.detail)) return "Enter a question of 1 to 500 characters.";
    if (body.detail) return body.detail;
  } catch {
    // fall through to the status line
  }
  return `The API answered ${response.status} ${response.statusText}.`;
}

// One line per step the agent streams: what happened, in the user's words.
function describe(event) {
  if (event.step === "model")
    return event.attempt === 1 ? `${event.config} wrote a SQL query` : `${event.config} wrote the query again (try ${event.attempt})`;
  if (event.step === "sql") return "The query passed the safety checks";
  if (event.step === "rows") return `DuckDB returned ${event.truncated ? "more than " : ""}${event.count} ${event.count === 1 ? "row" : "rows"}`;
  return `Sent back: ${event.reason}`;
}

// While waiting, the last step is still running, so it reads in the present tense.
function describeNow(event) {
  if (event.step === "model") return `${event.config} is writing the SQL${event.attempt > 1 ? ` (try ${event.attempt})` : ""}`;
  if (event.step === "sql") return "DuckDB is running the query";
  if (event.step === "rows") return "Writing the answer from the rows";
  return `Sent back: ${event.reason}`;
}

export default function App() {
  const [question, setQuestion] = useState("");
  const [configs, setConfigs] = useState(null); // null while loading
  const [config, setConfig] = useState("");
  const [status, setStatus] = useState("idle"); // idle | loading | done | error
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [startedAt, setStartedAt] = useState(0);
  const [steps, setSteps] = useState([]); // the agent's steps, streamed while it works and kept with the answer
  const latest = useRef(0);

  useEffect(() => {
    fetch("/configs")
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error())))
      .then((body) => {
        setConfigs(body.configs);
        setConfig(body.default || body.configs[0] || "");
      })
      .catch(() => {
        // configs stays null: a failed /configs call says nothing about whether a model is configured
        setStatus("error");
        setError("Can't reach the API. Start it with `make dev` and reload this page.");
      });
  }, []);

  async function ask(text) {
    const q = text.trim();
    if (!q || status === "loading") return;
    const id = ++latest.current;
    setQuestion(q);
    setStatus("loading");
    setStartedAt(Date.now());
    setSteps([]);
    setError("");
    try {
      const response = await fetch("/ask/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, config: config || null }),
      });
      if (!response.ok) {
        const message = await errorMessage(response);
        if (id !== latest.current) return; // a newer question was asked meanwhile
        setStatus("error");
        setError(message);
        return;
      }
      // One JSON object per line: each step, then "done" with the result or "error" with the reason.
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      let last = null;
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        const lines = buffer.split("\n");
        buffer = lines.pop();
        for (const line of lines.filter((l) => l.trim())) {
          const event = JSON.parse(line);
          if (id !== latest.current) return;
          if (event.step === "done" || event.step === "error") last = event;
          else setSteps((before) => [...before, event]);
        }
      }
      if (id !== latest.current) return;
      if (last?.step === "done") {
        setResult(last.result);
        setStatus("done");
      } else {
        setStatus("error");
        setError(last?.detail || "The connection closed before the answer arrived. Try again.");
      }
    } catch {
      if (id !== latest.current) return;
      setStatus("error");
      setError("Can't reach the API. Start it with `make dev` and try again.");
    }
  }

  const noModel = configs !== null && configs.length === 0;
  const busy = status === "loading";

  return (
    <>
      <header className="band">
        <div className="band-inner">
          <div className="title-row">
            <h1>Ask My Portfolio</h1>
            {configs && configs.length > 0 && (
              <div className="model">
                <label htmlFor="model">Model</label>
                <select id="model" value={config} onChange={(e) => setConfig(e.target.value)} disabled={busy}>
                  {configs.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
          <p className="lede">
            Plain-English questions about the four Kestrel accounts, 2026-01-02 to 2026-11-30. Every number comes from the SQL shown
            under it.
          </p>

          <form
            className="ask"
            onSubmit={(e) => {
              e.preventDefault();
              ask(question);
            }}
          >
            <label htmlFor="question" className="visually-hidden">
              Question
            </label>
            <input
              id="question"
              value={question}
              maxLength={500}
              placeholder="What was ACC-1 worth on 2026-09-30?"
              onChange={(e) => setQuestion(e.target.value)}
              autoComplete="off"
            />
            <button type="submit" disabled={busy || !question.trim()}>
              {busy ? "Asking…" : "Ask"}
            </button>
          </form>

          <section className="examples" aria-label="Questions from the brief">
            <h2>Questions from the brief</h2>
            <ul>
              {EXAMPLES.map((text) => (
                <li key={text}>
                  <button type="button" onClick={() => ask(text)} disabled={busy}>
                    {text}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        </div>
      </header>

      <main className="sheet" aria-live="polite">
        {noModel && (
          <p className="notice">No model is configured. Add an API key and model name to <code>.env</code>, as the README describes, then restart.</p>
        )}
        {status === "idle" && !noModel && (
          <p className="empty">Ask a question above or pick one from the brief. The answer comes with the steps the agent took, the SQL it ran and the rows it read.</p>
        )}
        {busy && <Thinking question={question} since={startedAt} steps={steps} />}
        {status === "error" && <p className="notice notice-error">{error}</p>}
        {status === "done" && result && <Result result={result} steps={steps} />}
      </main>
    </>
  );
}

function Thinking({ question, since, steps }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - since) / 1000));
  return (
    <article className="thinking">
      <p className="asked">{question}</p>
      <div className="trail-head">
        <h2 role="status">Working it out</h2>
        <span className="elapsed" aria-hidden="true">
          {seconds} s
        </span>
      </div>
      <ol className="trail">
        {steps.length === 0 && <li className="now">Sending the question</li>}
        {steps.map((event, k) => {
          const current = k === steps.length - 1;
          return (
            <li key={k} className={current ? "now" : event.step === "retry" ? "retry" : "done"}>
              {current ? describeNow(event) : describe(event)}
              {event.step === "sql" && (
                <pre className="trail-sql">
                  <code>{event.sql}</code>
                </pre>
              )}
            </li>
          );
        })}
      </ol>
      {seconds >= 15 && <p className="hint">Taking longer than usual: the free tier may be slow. The agent stops trying after 90 s.</p>}
    </article>
  );
}

// "631,818.64 USD (with cash: 1,011,411.53 USD)": the headline figure large, the bracketed notes under it.
function Figure({ answer }) {
  const cut = answer.indexOf(" (");
  if (cut <= 0) return <p className="figure">{answer}</p>;
  return (
    <>
      <p className="figure">{answer.slice(0, cut)}</p>
      <p className="figure-note">{answer.slice(cut + 1)}</p>
    </>
  );
}

function CopyButton({ text }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard blocked: the SQL is still selectable
    }
  }
  return (
    <button type="button" className="copy" onClick={copy}>
      {copied ? "Copied" : "Copy SQL"}
    </button>
  );
}

function Result({ result, steps }) {
  const answerIndex = result.columns.indexOf(result.answer_column);
  const numeric = result.columns.map((_, i) => result.rows.some((row) => typeof row[i] === "number"));
  const cellClass = (i) => [numeric[i] ? "num" : "", i === answerIndex ? "source" : ""].join(" ").trim() || undefined;
  return (
    <article className="result">
      <p className="asked">{result.question}</p>

      {result.refused && (
        <p className="notice notice-refused">
          <strong>Not answered.</strong> {result.reason}
        </p>
      )}
      {!result.refused && result.error && (
        <p className="notice notice-error">
          The agent could not write a working query in {result.attempts} tries. Last error: {result.error}
        </p>
      )}
      {result.answer && (
        <div className="answer">
          {result.rows.length > 1 ? (
            // The agent joins one "label: value" part per row with "; ".
            <>
              <ul className="figure-list">
                {result.answer
                  .split("; ")
                  .filter((part) => !part.startsWith("("))
                  .map((part, k) => (
                    <li key={k}>{part}</li>
                  ))}
              </ul>
              {result.answer
                .split("; ")
                .filter((part) => part.startsWith("("))
                .map((note, k) => (
                  <p key={k} className="figure-note">
                    {note}
                  </p>
                ))}
            </>
          ) : (
            <Figure answer={result.answer} />
          )}
          <p className="explanation">{result.explanation}</p>
        </div>
      )}

      {steps.length > 0 && (
        <section className="block">
          <h2>How it was worked out</h2>
          <ol className="trail">
            {steps.map((event, k) => (
              <li key={k} className={event.step === "retry" ? "retry" : "done"}>
                {describe(event)}
              </li>
            ))}
            {result.answer && <li className="done">Code wrote the answer from the rows</li>}
          </ol>
        </section>
      )}

      {result.sql && (
        <section className="block">
          <div className="block-head">
            <h2>{result.error ? "Last SQL tried" : "SQL that ran"}</h2>
            <CopyButton text={result.sql} />
          </div>
          <pre className="sql">
            <code>{result.sql}</code>
          </pre>
        </section>
      )}

      {result.columns.length > 0 && (
        <section className="block">
          <h2>{result.truncated ? "First 200 rows used" : `Rows used (${result.rows.length})`}</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  {result.columns.map((c, i) => (
                    <th key={i} scope="col" className={cellClass(i)}>
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.rows.map((row, r) => (
                  <tr key={r}>
                    {row.map((cell, i) => (
                      <td key={i} className={cellClass(i)}>
                        {formatCell(cell)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {answerIndex >= 0 && <p className="hint">The answer comes from the highlighted column.</p>}
        </section>
      )}

      <ul className="meta" aria-label="Run details">
        <li>Model {result.config}</li>
        <li>{(result.latency_ms / 1000).toFixed(1)} s</li>
        <li>
          {result.attempts} {result.attempts === 1 ? "model call" : "model calls"}
        </li>
      </ul>
    </article>
  );
}
