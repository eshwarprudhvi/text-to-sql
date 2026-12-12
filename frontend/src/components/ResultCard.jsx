import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import ClarificationCard from "./ClarificationCard.jsx";
import ResultsTable from "./ResultsTable.jsx";

const STATUS_LABELS = {
  success: "Answered",
  unanswerable: "Can't answer",
  failed: "Failed",
  error: "Error",
  needs_clarification: "Needs your input",
  streaming: "Working…",
};

// How the agent read the question: rewritten version, assumptions, and the
// real database values it found for names the user typed.
function Interpretation({ result }) {
  const entities = (result.entities ?? []).filter((e) => e.status !== "skipped");
  if (!result.rewritten_question && !result.assumptions?.length && !entities.length) return null;

  return (
    <section className="interpretation">
      {result.rewritten_question && (
        <p>
          <span className="label">Interpreted as</span> {result.rewritten_question}
        </p>
      )}
      {result.assumptions?.length > 0 && (
        <ul className="assumptions">
          {result.assumptions.map((a) => (
            <li key={a}>{a}</li>
          ))}
        </ul>
      )}
      {entities.length > 0 && (
        <div className="entities">
          {entities.map((e) => (
            <span key={e.value} className={`entity entity-${e.status}`} title={e.message}>
              {e.value}
              {e.matches.length > 0 && (
                <>
                  {" → "}
                  {[...new Set(e.matches.map((m) => m.value))].join(" / ")}
                </>
              )}
              {e.status === "not_found" && " (not found)"}
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

export default function ResultCard({ result, onClarify }) {
  const [copied, setCopied] = useState(false);
  const needsInput = result.status === "needs_clarification" && result.clarification;
  const streaming = result.status === "streaming";
  // rows can arrive (streaming "result" event) before the answer text does
  const hasRows = result.status === "success" || (streaming && result.columns?.length > 0);

  async function copySql() {
    await navigator.clipboard.writeText(result.sql);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="card result">
      <div className="result-head">
        <h2 className="question">{result.question}</h2>
        <span className={`badge badge-${result.status}`}>
          {STATUS_LABELS[result.status] ?? result.status}
        </span>
      </div>

      {needsInput ? (
        <ClarificationCard clarification={result.clarification} onAnswer={onClarify} />
      ) : streaming ? (
        result.answer ? (
          // the answer is arriving token by token
          <div className="answer streaming-answer">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{result.answer}</ReactMarkdown>
          </div>
        ) : (
          <div className="progress">
            <span className="spinner" /> {result.progress}…
          </div>
        )
      ) : (
        <>
          <Interpretation result={result} />

          <div className="answer">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{result.answer}</ReactMarkdown>
          </div>

          <div className="meta">
            <span>Attempts: {result.attempts}</span>
            <span>Valid SQL: {result.is_valid ? "yes" : "no"}</span>
            {result.status === "success" && (
              <span>
                Rows: {result.row_count}
                {result.truncated ? " (truncated)" : ""}
              </span>
            )}
          </div>
        </>
      )}

      {result.sql && (
        <section>
          <div className="section-head">
            <h3>SQL</h3>
            <button type="button" className="link" onClick={copySql}>
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
          <pre className="sql">{result.sql}</pre>
        </section>
      )}

      {hasRows && (
        <section>
          <h3>Results</h3>
          <ResultsTable columns={result.columns} rows={result.rows} />
        </section>
      )}
    </div>
  );
}
