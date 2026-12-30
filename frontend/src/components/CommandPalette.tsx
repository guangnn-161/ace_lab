import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

const filters = ["All", "Views", "Quant Actions", "Projects", "Web & Agents"] as const;
export type Entry = {
  id: string; label: string; filter: typeof filters[number]; icon?: ReactNode; shortcut?: string; run: () => void;
};

function matches(query: string, label: string) {
  let start = 0;
  const text = label.toLowerCase();
  for (const char of query.toLowerCase().replace(/\s/g, "")) {
    const index = text.indexOf(char, start);
    if (index < 0) return false;
    start = index + 1;
  }
  return true;
}

export function CommandPalette({ entries, recent, close, remember }: {
  entries: Entry[]; recent: string[]; close: () => void; remember: (id: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const selected = useRef<HTMLButtonElement>(null);
  const [query, search] = useState("");
  const [filter, setFilter] = useState(0);
  const [index, select] = useState(0);
  const visible = entries.filter(e => (!filter || e.filter === filters[filter]) && matches(query, e.label));
  const history = filter || query ? [] : recent.flatMap(id => visible.filter(e => e.id === id));
  const rest = visible.filter(e => !history.includes(e));
  const groups: [string, Entry[]][] = [
    ["Recent", history], ["Go to", rest.filter(e => e.id.startsWith("view-"))],
    ["Actions", rest.filter(e => !e.id.startsWith("view-") && e.filter !== "Projects")],
    ["Projects", rest.filter(e => e.filter === "Projects")],
  ];
  const list = groups.flatMap(([, items]) => items);
  const active = list[Math.min(index, list.length - 1)];
  useLayoutEffect(() => {
    const previous = document.activeElement;
    const node = dialog.current!;
    node.showModal();
    input.current?.focus();
    return () => { node.close(); if (previous instanceof HTMLElement) previous.focus(); };
  }, []);
  useLayoutEffect(() => { selected.current?.scrollIntoView({ block: "nearest" }); }, [active?.id]);
  function change(i: number) {
    setFilter((i + filters.length) % filters.length);
    select(0);
    input.current?.focus();
  }
  function execute(entry: Entry) {
    remember(entry.id);
    close();
    entry.run();
  }
  return <dialog ref={dialog} className="palette" aria-label="Command palette" onCancel={close}
    onKeyDown={event => {
      if (event.nativeEvent.isComposing) return;
      const key = event.key;
      if (key === "Tab") change(filter + (event.shiftKey ? -1 : 1));
      else if (key === "Enter" && active) execute(active);
      else if ((key === "ArrowDown" || key === "ArrowUp") && active)
        select((list.indexOf(active) + (key === "ArrowDown" ? 1 : -1) + list.length) % list.length);
      else return;
      event.preventDefault();
    }}>
    <input ref={input} role="combobox" aria-expanded="true" aria-controls="commands" aria-label="Search commands"
      aria-activedescendant={active && "cmd-" + active.id} placeholder="Search or run a command"
      value={query} onChange={e => { search(e.target.value); select(0); }} />
    <div className="row filters">{filters.map((name, i) =>
      <button key={name} aria-pressed={i === filter} onClick={() => change(i)}>{name}</button>)}</div>
    <div className="scroll" role="listbox" id="commands">
      {!list.length && <p>No matching commands.</p>}
      {groups.map(([name, items]) => items.length > 0 && <div key={name} role="group" aria-label={name}>
        <small>{name}</small>
        {items.map(entry => <button key={entry.id} id={"cmd-" + entry.id} role="option"
          ref={active === entry ? selected : undefined} aria-selected={active === entry} className="list-row"
          onClick={() => execute(entry)}>{entry.icon}<span className="grow">{entry.label}</span>
          {entry.shortcut && <kbd>{entry.shortcut}</kbd>}</button>)}
      </div>)}
    </div>
    <div className="legend">↑ ↓ Select　 Enter Open　 Tab Filter　 Esc Close</div>
  </dialog>;
}
