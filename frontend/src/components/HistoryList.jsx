export default function HistoryList({ history, onSelect }) {
  if (!history.length) return null;

  return (
    <div className="card panel">
      <h3>Recent questions</h3>
      <ul className="history">
        {history.map((item, i) => (
          <li key={i}>
            <button type="button" onClick={() => onSelect(item)} title={item.question}>
              <span className={`dot-small dot-${item.status}`} />
              {item.question}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
