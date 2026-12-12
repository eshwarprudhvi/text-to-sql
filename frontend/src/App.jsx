import { useEffect, useRef, useState } from "react";
import { askQuestionStream, getHealth, getSchema } from "./api.js";
import QueryForm from "./components/QueryForm.jsx";
import ResultCard from "./components/ResultCard.jsx";
import SchemaPanel from "./components/SchemaPanel.jsx";
import HistoryList from "./components/HistoryList.jsx";

export default function App() {
  const [health, setHealth] = useState("checking"); // checking | ok | down
  const [schema, setSchema] = useState(null);
  const [schemaError, setSchemaError] = useState(null);

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);
  const abortRef = useRef(null); // lets a new question cancel the one still streaming

  useEffect(() => {
    getHealth()
      .then(() => setHealth("ok"))
      .catch(() => setHealth("down"));
    getSchema()
      .then(setSchema)
      .catch((e) => setSchemaError(e.message));
  }, []);

  async function handleAsk(question, clarification = null) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError(null);
    // show a card straight away and fill it in as events arrive
    setResult({
      question,
      status: "streaming",
      progress: "Starting",
      answer: "",
      sql: null,
      columns: [],
      rows: [],
      row_count: 0,
      truncated: false,
    });

    try {
      const response = await askQuestionStream(question, clarification, {
        signal: controller.signal,
        onEvent: (event, data) => {
          if (event === "progress") {
            setResult((r) => ({ ...r, progress: data.label }));
          } else if (event === "result") {
            setResult((r) => ({ ...r, ...data })); // sql, columns, rows, row_count, truncated
          } else if (event === "token") {
            setResult((r) => ({ ...r, answer: r.answer + data.text }));
          }
        },
      });
      setResult(response); // the complete final response replaces the live one
      setHistory((h) => [response, ...h].slice(0, 20));
    } catch (e) {
      if (e.name === "AbortError") return; // replaced by a newer question
      setResult(null);
      setError(e.message);
    } finally {
      if (abortRef.current === controller) setLoading(false);
    }
  }

  return (
    <div className="app">
      <header className="header">
        <div>
          <h1>Text-to-SQL Agent</h1>
          <p className="subtitle">Ask questions about your data in plain English.</p>
        </div>
        <span className={`health health-${health}`}>
          <span className="dot" />
          {health === "ok" ? "Connected" : health === "down" ? "Backend offline" : "Checking…"}
        </span>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <SchemaPanel schema={schema} error={schemaError} />
          <HistoryList
            history={history}
            onSelect={(item) => {
              setError(null);
              setResult(item);
            }}
          />
        </aside>

        <main className="main">
          <QueryForm onSubmit={handleAsk} loading={loading} />

          {error && <div className="card error-card">{error}</div>}
          {result && (
            <ResultCard
              result={result}
              // re-ask the SAME question together with the user's answer
              onClarify={(answer) =>
                handleAsk(result.question, {
                  question: result.clarification.question,
                  answer,
                })
              }
            />
          )}
        </main>
      </div>
    </div>
  );
}
