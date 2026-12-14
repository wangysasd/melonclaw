export function RunDetails({ items, title, open }: { items: string[]; title: string; open?: boolean }) {
  return items.length ? <details open={open}>
    <summary>{title}（{items.length} 项）</summary>
    <ul>{items.map((label, index) => <li key={index}>{label}</li>)}</ul>
  </details> : null;
}
