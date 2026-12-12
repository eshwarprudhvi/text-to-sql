// The API sends numbers, and decimals (e.g. prices) as numeric strings like "499.00"
const isNumeric = (v) =>
  typeof v === "number" || (typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v));

function formatCell(value) {
  if (value === null || value === undefined) return <span className="null">NULL</span>;
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export default function ResultsTable({ columns, rows }) {
  if (!rows.length) return <p className="muted">No rows returned.</p>;

  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c} className={isNumeric(row[c]) ? "num" : ""}>
                  {formatCell(row[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
