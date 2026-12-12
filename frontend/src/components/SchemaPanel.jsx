import { useState } from "react";

function Table({ name, info }) {
  const [open, setOpen] = useState(false);
  const fkMap = Object.fromEntries(info.foreign_keys.map((fk) => [fk.column, fk.references]));

  return (
    <li className="schema-table">
      <button type="button" className="schema-toggle" onClick={() => setOpen(!open)}>
        <span className="caret">{open ? "▾" : "▸"}</span>
        {name}
        <span className="muted small">{info.columns.length} cols</span>
      </button>
      {open && (
        <ul className="columns">
          {info.columns.map((col) => (
            <li key={col.name}>
              <span className="col-name">
                {col.name}
                {col.primary_key && <span className="tag">PK</span>}
                {fkMap[col.name] && (
                  <span className="tag fk" title={`references ${fkMap[col.name]}`}>
                    FK
                  </span>
                )}
              </span>
              <span className="col-type">{col.type}</span>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

export default function SchemaPanel({ schema, error }) {
  return (
    <div className="card panel">
      <h3>Database schema</h3>
      {error && <p className="muted small">Couldn't load schema: {error}</p>}
      {!schema && !error && <p className="muted small">Loading…</p>}
      {schema && (
        <ul className="schema-list">
          {Object.entries(schema.tables).map(([name, info]) => (
            <Table key={name} name={name} info={info} />
          ))}
        </ul>
      )}
    </div>
  );
}
