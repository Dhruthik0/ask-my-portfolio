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

export default function App() {
  const [question, setQuestion] = useState("");
  const [configs, setConfigs] = useState(null); // null while loading
  const [config, setConfig] = useState("");
  const [status, setStatus] = useState("idle"); // idle | loading | done | error
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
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
    setError("");
    try {
      const response = await fetch("/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, config: config || null }),
      });
      const message = response.ok ? null : await errorMessage(response);
      const body = response.ok ? await response.json() : null;
      if (id !== latest.current) return; // a newer question was asked meanwhile
      if (message) {
        setStatus("error");
        setError(message);
      } else {
        setResult(body);
        setStatus("done");
      }
    } catch {
      if (id !== latest.current) return;
      setStatus("error");
      setError("Can't reach the API. Start it with `make dev` and try again.");
    }
  }

  const noModel = configs !== null && configs.length === 0;

  return (
    <main className="page">
      <header className="masthead">
        <h1>Ask My Portfolio</h1>
        <p>Ask about the Kestrel accounts in plain English. Every number comes from the SQL shown under it.</p>
      </header>

      <form
        className="ask"
        onSubmit={(e) => {
          e.preventDefault();
          ask(question);
        }}
      >
        <label htmlFor="question">Question</label>
        <div className="ask-row">
          <input
            id="question"
            value={question}
            maxLength={500}
            placeholder="What was ACC-1 worth on 2026-09-30?"
            onChange={(e) => setQuestion(e.target.value)}
            autoComplete="off"
          />
          <button type="submit" disabled={status === "loading" || !question.trim()}>
            {status === "loading" ? "Asking…" : "Ask"}
          </button>
        </div>
        {configs && configs.length > 0 && (
          <div className="model">
            <label htmlFor="model">Model</label>
            <select id="model" value={config} onChange={(e) => setConfig(e.target.value)}>
              {configs.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
        )}
      </form>

      {noModel && (
        <p className="notice">No model is configured. Add an API key and model name to <code>.env</code>, as the README describes, then restart.</p>
      )}

      <section className="examples" aria-label="Example questions">
        <h2>Questions from the brief</h2>
        <ul>
          {EXAMPLES.map((text) => (
            <li key={text}>
              <button type="button" onClick={() => ask(text)} disabled={status === "loading"}>
                {text}
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="result" aria-live="polite">
        {status === "loading" && <p className="muted">Writing and running the query…</p>}
        {status === "error" && <p className="notice notice-error">{error}</p>}
        {status === "done" && result && <Result result={result} />}
      </section>
    </main>
  );
}

function Result({ result }) {
  const answerIndex = result.columns.indexOf(result.answer_column);
  const numeric = result.columns.map((_, i) => result.rows.some((row) => typeof row[i] === "number"));
  const cellClass = (i) => [numeric[i] ? "num" : "", i === answerIndex ? "source" : ""].join(" ").trim() || undefined;
  return (
    <>
      <p className="asked">{result.question}</p>
      {result.refused && <p className="notice notice-refused">Not answered: {result.reason}</p>}
      {!result.refused && result.error && (
        <p className="notice notice-error">The agent could not write a working query in {result.attempts} tries. Last error: {result.error}</p>
      )}
      {result.answer && (
        <div className="answer">
          {result.rows.length > 1 ? (
            // The agent joins one "label: value" part per row with "; ".
            <ul className="figure-list">
              {result.answer.split("; ").map((part, k) => (
                <li key={k}>{part}</li>
              ))}
            </ul>
          ) : (
            <p className="figure">{result.answer}</p>
          )}
          <p className="explanation">{result.explanation}</p>
        </div>
      )}

      {result.sql && (
        <div className="working">
          <h2>{result.error ? "Last SQL tried" : "SQL that ran"}</h2>
          <pre>
            <code>{result.sql}</code>
          </pre>
        </div>
      )}

      {result.columns.length > 0 && (
        <div className="working">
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
          {answerIndex >= 0 && <p className="muted small">The highlighted column is where the answer comes from.</p>}
        </div>
      )}

      <p className="meta">
        Model {result.config}, {(result.latency_ms / 1000).toFixed(1)} s, {result.tokens_in.toLocaleString("en-US")} tokens in and{" "}
        {result.tokens_out.toLocaleString("en-US")} out, {result.attempts} {result.attempts === 1 ? "attempt" : "attempts"}.
      </p>
    </>
  );
}
