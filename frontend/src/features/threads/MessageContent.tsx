import { useEffect, useState, type ReactNode } from "react";

type Props = { content: string; kind?: string; onSendToAlphaLab?: (expr: string) => void };

function inline(text: string) {
  const nodes: ReactNode[] = [];
  const tokens = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/gi;
  let start = 0;
  for (const match of text.matchAll(tokens)) {
    const [raw, code, bold, label, href] = match;
    const index = match.index!;
    nodes.push(text.slice(start, index));
    if (code) nodes.push(<code key={index}>{code}</code>);
    else if (bold) nodes.push(<strong key={index}>{bold}</strong>);
    else if (URL.canParse(href)) nodes.push(<a key={index} href={href} rel="noopener noreferrer" target="_blank">{label}</a>);
    else nodes.push(raw);
    start = index + raw.length;
  }
  return [...nodes, text.slice(start)];
}

function CodeBlock({ language, content, onSendToAlphaLab }: Props & { language: string }) {
  const [copy, setCopy] = useState("Copy");
  useEffect(() => {
    if (copy === "Copy") return;
    const timer = window.setTimeout(() => setCopy("Copy"), 1800);
    return () => clearTimeout(timer);
  }, [copy, content]);
  const expression = /^(fastexpr|alpha|text)?$/i.test(language) || /\b(rank\b|ts_|group_)/i.test(content)
    || (/\([^)]*\)/.test(content) && /[-+*/^=<>]/.test(content));
  return <div className="message-code">
    <div className="row wrap">
      <span className="grow">{language || "text"}</span>
      {onSendToAlphaLab && expression && content.trim() &&
        <button type="button" onClick={() => onSendToAlphaLab(content)}>→ Queue Candidate</button>}
      <button type="button" onClick={async () => {
        try { await navigator.clipboard.writeText(content); setCopy("Copied"); }
        catch { setCopy("Copy failed"); }
      }}>{copy}</button>
    </div>
    <pre tabIndex={0}><code>{content}</code></pre>
  </div>;
}

export function MessageContent({ content, kind, onSendToAlphaLab }: Props) {
  if (kind === "handoff") return <div className="handoff"><span>{content}</span></div>;
  const lines = content.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  const listItem = /^\s*([-*+]|\d+\.)\s+(.+)$/;
  let i = 0;
  while (i < lines.length) {
    const key = i;
    const line = lines[i++];
    const fence = line.match(/^\s*```\s*(\S*)/);
    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    const list = line.match(listItem);
    if (fence) {
      const start = i;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) i++;
      blocks.push(<CodeBlock key={key} language={fence[1]} content={lines.slice(start, i).join("\n")}
        onSendToAlphaLab={onSendToAlphaLab} />);
      i++;
    } else if (heading) {
      const Heading = (["h1", "h2", "h3"] as const)[heading[1].length - 1];
      blocks.push(<Heading key={key}>{inline(heading[2])}</Heading>);
    } else if (list) {
      const ordered = list[1].endsWith(".");
      const List = ordered ? "ol" : "ul";
      const items = [list[2]];
      while (i < lines.length) {
        const next = lines[i].match(listItem);
        if (!next || next[1].endsWith(".") !== ordered) break;
        items.push(next[2]);
        i++;
      }
      blocks.push(<List key={key} start={ordered ? parseInt(list[1], 10) : undefined}>
        {items.map((item, index) => <li key={index}>{inline(item)}</li>)}
      </List>);
    } else if (line.trim()) blocks.push(<div key={key}>{inline(line)}</div>);
    else blocks.push(<div key={key} className="message-gap" />);
  }
  return <div className="message-content">{blocks}</div>;
}
