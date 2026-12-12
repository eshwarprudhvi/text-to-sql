import { useState } from "react";

const EXAMPLES = [
  "Which customers live in Hyderabad?",
  "Which product has sold the most units?",
  "Total revenue per customer",
  "Show all orders with customer and product names",
];

export default function QueryForm({ onSubmit, loading }) {
  const [question, setQuestion] = useState("");

  function submit(text) {
    const q = text.trim();
    if (!q || loading) return;
    setQuestion(q);
    onSubmit(q);
  }

  return (
    <form
      className="card query-form"
      onSubmit={(e) => {
        e.preventDefault();
        submit(question);
      }}
    >
      <textarea
        value={question}
        onChange={(e) => setQuestion(e.target.value)}
        onKeyDown={(e) => {
          // Enter submits, Shift+Enter adds a new line
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            submit(question);
          }
        }}
        placeholder="e.g. Which customers live in Hyderabad?"
        rows={3}
        maxLength={1000}
        disabled={loading}
      />
      <div className="form-row">
        <div className="examples">
          {EXAMPLES.map((ex) => (
            <button
              key={ex}
              type="button"
              className="chip"
              onClick={() => submit(ex)}
              disabled={loading}
            >
              {ex}
            </button>
          ))}
        </div>
        <button type="submit" className="primary" disabled={loading || !question.trim()}>
          {loading ? "Asking…" : "Ask"}
        </button>
      </div>
    </form>
  );
}
