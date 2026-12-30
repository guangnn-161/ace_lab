import { useEffect, useRef, useState } from "react";
import { object, rowList, rows, scopeLabel, scopeQuery, str, type Row } from "../../lib/studioApi";
import { Card, display, Feedback, metric, useStudio, type QuantProps } from "./shared";

const FIELD_LIMIT = 200;

function useSearch(text: string) {
  const [value, setValue] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setValue(text.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [text]);
  return value;
}

export function DataCatalogView({ ctx, update, ask, go }: QuantProps) {
  const [category, setCategory] = useState("");
  const [search, setSearch] = useState("");
  const [field, setField] = useState("");
  const [dataset, setDataset] = useState("");
  const [offset, page] = useState(0);
  const [selectedOnly, setSelectedOnly] = useState(false);
  const [limitHit, setLimitHit] = useState(false);
  const lastFieldIndex = useRef<number>();
  const health = useStudio("catalog/health");
  const options = useStudio("data/options");
  const query = scopeQuery(ctx);
  query.set("category", category);
  query.set("search", useSearch(search));
  const datasets = useStudio("catalog/datasets?" + query);
  const list = rows(datasets.data, "datasets");
  const active = list.find(r => r.id === dataset) ?? list[0];
  const id = str(active?.id);
  const filters = scopeQuery(ctx);
  filters.set("dataset_ids", id);
  filters.set("search", useSearch(field));
  filters.set("limit", "100");
  filters.set("offset", String(offset));
  const fields = useStudio(id ? "catalog/fields?" + filters : "");
  useEffect(() => { page(0); }, [id, field, ctx.region, ctx.delay, ctx.universe]);
  const pinned = new Set(ctx.selected_fields);
  const visible = rows(fields.data, "fields").filter(r => !selectedOnly || pinned.has(str(r.id)));
  const fieldIds = visible.map(r => str(r.id));
  const virginIds = visible.filter(r => r.is_virgin === true).map(r => str(r.id)).filter(Boolean);
  const selectedCount = fieldIds.filter(value => pinned.has(value)).length;
  const allSelected = !!fieldIds.length && selectedCount === fieldIds.length;
  const listKey = JSON.stringify([filters.toString(), selectedOnly, fieldIds]);
  useEffect(() => { lastFieldIndex.current = undefined; }, [listKey]);

  function changeFields(ids: string[], mode: "add" | "remove" | "toggle") {
    void update(current => {
      const next = new Set(current.selected_fields);
      const remove = mode === "remove" || (mode === "toggle" && next.has(ids[0]));
      for (const value of ids) {
        if (remove) next.delete(value);
        else if (value) next.add(value);
      }
      setLimitHit(next.size > FIELD_LIMIT);
      return { selected_fields: [...next].slice(0, FIELD_LIMIT) };
    });
  }
  function toggleField(index: number, shift: boolean) {
    const anchor = lastFieldIndex.current;
    lastFieldIndex.current = index;
    if (shift && anchor !== undefined) {
      window.getSelection()?.removeAllRanges();
      const range = fieldIds.slice(Math.min(anchor, index), Math.max(anchor, index) + 1);
      changeFields(range, pinned.has(fieldIds[index]) ? "remove" : "add");
    } else changeFields([fieldIds[index]], "toggle");
  }
  function clearFields() {
    lastFieldIndex.current = undefined;
    setLimitHit(false);
    setSelectedOnly(false);
    void update(() => ({ selected_fields: [] }));
  }
  function explorer(data: Row[], datasets: boolean) {
    if (!data.length) return <p>No {datasets ? "datasets" : "fields"} match this scope and search. Check the local catalog.</p>;
    return <div className="scroll ledger catalog"><table>
      <thead><tr><th>{datasets ? "Pin" : <input type="checkbox"
        aria-label={allSelected ? "Deselect all visible" : "Select all visible"}
        checked={allSelected} ref={node => { if (node) node.indeterminate = selectedCount > 0 && !allSelected; }}
        onChange={() => changeFields(fieldIds, allSelected ? "remove" : "add")} />}</th>
        <th>{datasets ? "Dataset" : "Field"}</th><th className="numeric">Coverage</th>
        <th className="numeric">{datasets ? "Value" : "Date Cov"}</th><th className="numeric">Alphas</th></tr></thead>
      <tbody>{data.map((r, i) => {
        const value = str(r.id);
        const isSelected = datasets ? id === value : pinned.has(value);
        return <tr key={value || i} className="clickable" data-selected={isSelected} onClick={e => {
          if (!value || (e.target as Element).closest("details, summary, a, button, input")) return;
          if (datasets) setDataset(value);
          else toggleField(i, e.shiftKey);
        }}>
        <td>{datasets ? <input type="checkbox" aria-label={"Pin " + value} disabled={!value}
          checked={ctx.selected_datasets.includes(value)} onClick={e => e.stopPropagation()}
          onChange={() => update(c => ({ selected_datasets: c.selected_datasets.includes(value)
            ? c.selected_datasets.filter(v => v !== value) : [...c.selected_datasets, value] }))} />
          : <input type="checkbox" aria-label={"Pin " + value} disabled={!value} checked={isSelected}
            onChange={e => toggleField(i, (e.nativeEvent as MouseEvent).shiftKey)} />}</td>
        <td>{datasets ? <button className="quiet" aria-pressed={id === r.id} onClick={() => setDataset(str(r.id))}>
          {display(r.name || r.id)}</button> : <><b>{display(r.id)}</b>
            {r.is_virgin === true && <> <span className="badge">Virgin</span></>}</>}
          <p>{datasets ? display(r.id) : display(r.type)}</p>
          <details><summary>Description</summary><p>{display(r.description)}</p></details>
        </td>
        <td className="numeric">{metric(r.coverage, true)}</td>
        <td className="numeric">{datasets ? metric(r.valueScore) : metric(r.dateCoverage, true)}</td>
        <td className="numeric">{metric(r.alphaCount)}</td>
      </tr>; })}</tbody>
    </table></div>;
  }
  return <div className="stack quant">
    <header><small>{scopeLabel(ctx)}</small><h1>Data &amp; Catalog</h1></header>
    <div className="row wrap">
      <select aria-label="Category" value={category} onChange={e => setCategory(e.target.value)}>
        <option value="">All categories</option>
        {rows(health.data, "categories").map(r => <option key={str(r.category)}>{str(r.category)}</option>)}
      </select>
      <input className="grow" type="search" aria-label="Search datasets" placeholder="Search datasets" value={search} onChange={e => setSearch(e.target.value)} />
      <button className="primary" onClick={() => go("alpha")}>
        {ctx.selected_fields.length ? `Launch AI Mission (${ctx.selected_fields.length} pinned)` : "Launch AI Mission"}
      </button>
      <button disabled={!ctx.selected_fields.length} onClick={() => ask(
        "Propose testable FastExpr hypotheses for " + scopeLabel(ctx) + " using pinned fields " + ctx.selected_fields.join(", ") +
        (ctx.selected_datasets.length ? " from datasets " + ctx.selected_datasets.join(", ") : "") + ". Explain the risks and validate offline."
      )}>Ask Agent with Pinned Fields</button>
      <button disabled={!ctx.selected_fields.length} onClick={() => go("master", "explore")}>Send to Master Regular</button>
    </div>
    <Feedback resource={health} /><Feedback resource={options} />
    <p>{metric(object(health.data).contexts)} catalog contexts · {metric(rowList(options.data, "records")?.length)} account options ·
      {" "}{ctx.selected_datasets.length} datasets and {ctx.selected_fields.length} fields pinned</p>
    {str(object(options.data).warning) && <p className="warn">{str(object(options.data).warning)}</p>}
    {!!ctx.selected_fields.length && <div className="row wrap pinned-fields">
      <button className="quiet" onClick={clearFields}>Clear all</button>
      {ctx.selected_fields.map(f => <button className="pinned-chip" key={f} aria-label={"Remove " + f}
        onClick={() => changeFields([f], "remove")}>{f} <span aria-hidden="true">×</span></button>)}
    </div>}
    <div className="quant-grid">
      <Card title="Datasets" resource={datasets}>{explorer(list, true)}</Card>
      <section className="panel stack">
        <h2>Field inspector · {id || "—"}</h2>
        <input type="search" value={field} aria-label="Search fields" placeholder="Search fields" onChange={e => setField(e.target.value)} />
        <div className="field-toolbar row wrap" role="group" aria-label="Field selection">
          <button disabled={!fieldIds.length || allSelected} onClick={() => changeFields(fieldIds, "add")}>Select Page</button>
          <button disabled={!virginIds.some(value => !pinned.has(value))} onClick={() => changeFields(virginIds, "add")}>Select Virgin</button>
          <button aria-pressed={selectedOnly} onClick={() => setSelectedOnly(v => !v)}>Selected Only ({ctx.selected_fields.length})</button>
          <button disabled={!pinned.size} onClick={clearFields}>Clear Fields</button>
          <span>{ctx.selected_fields.length} / {FIELD_LIMIT} pinned</span>
        </div>
        {(limitHit || pinned.size === FIELD_LIMIT) && <p className="warn" role="status">Only 200 fields can be pinned. Remove a field to add another.</p>}
        <Feedback resource={fields} />
        {!id ? <p>Select a dataset to inspect its fields.</p> : fields.data !== undefined && (
          selectedOnly && !visible.length ? <p>No pinned fields on this page.</p> : explorer(visible, false))}
        <div className="row"><button disabled={!offset} onClick={() => page(offset - 100)}>Previous</button>
          <button disabled={object(fields.data).page_full !== true} onClick={() => page(offset + 100)}>Next</button></div>
      </section>
    </div>
  </div>;
}
