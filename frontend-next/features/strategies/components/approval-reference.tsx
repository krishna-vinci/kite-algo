/** Shortest shared prefix length (at least 8) that tells every visible request apart. */
export function referenceLength(ids: string[]): number {
  const unique = new Set(ids).size;
  const longest = Math.max(8, ...ids.map((id) => id.length));
  let length = 8;
  while (length < longest && new Set(ids.map((id) => id.slice(0, length))).size < unique) length += 1;
  return length;
}

/** Show the same request identifier beside both approval actions. */
export function ApprovalReference({ id, length }: Readonly<{ id: string; length: number }>) {
  return (
    <details className="min-w-0 text-xs text-muted-foreground">
      <summary className="cursor-pointer break-all" id={`request-${id}`}>
        Ref {id.slice(0, length)}{id.length > length ? "…" : ""}
      </summary>
      <code className="break-all">{id}</code>
    </details>
  );
}
