const CODE_LINE = /^- Line \d+: /;

/** Prose stays in view. Quoted code lines are folded away until asked for. */
export function StrategyAnswerBody({ text }: Readonly<{ text: string }>) {
  const parts: { code: boolean; lines: string[] }[] = [];
  for (const line of text.split("\n")) {
    const code = CODE_LINE.test(line);
    const part = parts.at(-1);
    if (part?.code === code) part.lines.push(line);
    else parts.push({ code, lines: [line] });
  }
  return parts.map(({ code, lines }, index) => code ? (
    <details key={index} className="min-w-0 rounded-md border px-2.5">
      <summary className="min-h-9 cursor-pointer content-center text-[13px] text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring">
        Code lines ({lines.length})
      </summary>
      <p className="pb-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere">{lines.join("\n")}</p>
    </details>
  ) : (
    <p key={index} className="text-sm whitespace-pre-wrap wrap-anywhere">{lines.join("\n")}</p>
  ));
}
