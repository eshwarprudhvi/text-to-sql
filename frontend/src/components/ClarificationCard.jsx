import { useState } from "react";

// Shown when the agent needs the user to pick a meaning before it writes SQL.
export default function ClarificationCard({ clarification, onAnswer }) {
  const [custom, setCustom] = useState("");

  function submitCustom(e) {
    e.preventDefault();
    const answer = custom.trim();
    if (answer) onAnswer(answer);
  }

  return (
    <div className="clarify">
      <p className="clarify-question">{clarification.question}</p>

      <div className="clarify-options">
        {clarification.options.map((option) => (
          <button key={option} type="button" className="option" onClick={() => onAnswer(option)}>
            {option}
          </button>
        ))}
      </div>

      <form className="clarify-custom" onSubmit={submitCustom}>
        <input
          value={custom}
          onChange={(e) => setCustom(e.target.value)}
          placeholder="Or type your own answer…"
          maxLength={500}
        />
        <button type="submit" className="primary" disabled={!custom.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
